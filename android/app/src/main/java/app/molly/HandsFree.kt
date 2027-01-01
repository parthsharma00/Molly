package app.molly

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.time.Duration
import java.time.Instant
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/** What [HandsFree] needs from the phone and the rest of Molly, so its rules can be tested without either. */
interface Surroundings {
    fun setting(key: String): String?
    fun set(key: String, value: String)
    val mayRecord: Boolean
    val paused: Boolean
    val phoneLocked: Boolean
    /** The phone's speech recognition is taking a request, so it needs the microphone. */
    val hearing: Boolean
    /** Molly is hearing a request, working on it or speaking. */
    val talking: Boolean
    val battery: Int
    val degrees: Int?
    /** Starts the service that keeps the microphone allowed. Throws when Android refuses. */
    fun start()
    fun stop()
    fun beep()
    /** Takes a spoken request. On a locked phone nothing is opened. */
    fun takeRequest(locked: Boolean)
    fun dropRequest()
    /** The last spoken request had no words in it. */
    val nothingHeard: Boolean
    /** A notification, for when listening ended or couldn't start. */
    fun tell(text: String)
    fun log(text: String, e: Exception)
}

/**
 * Listens for "Hey Molly" when the user has switched it on. Android keeps its low-power listening hardware for apps that
 * come with the phone, so this keeps the microphone open in a service that Android always shows. The sound goes through
 * the [Spotter] a tenth of a second at a time and is then gone: it is never stored or sent. Switch it on and off from
 * the main thread. [tick] is a tenth of a second, except in tests.
 */
class HandsFree(private val around: Surroundings, private val mics: Microphones, private val source: SpotterSource,
                scope: CoroutineScope, private val main: CoroutineDispatcher, private val tick: Long = 100) : Ears {
    /** WAITING can't hear, for the reason in the note. ACTIVE is while Molly deals with a request. */
    enum class Step { OFF, LISTENING, ACTIVE, WAITING, PROBLEM }
    data class State(val step: Step = Step.OFF, val mic: String = "", val note: String = "", val level: Float = 0f)
    val state = MutableStateFlow(State())

    var enabled: Boolean get() = around.setting("hands_free") == "1"; private set(v) = around.set("hands_free", if (v) "1" else "0")
    /** Listen while the phone is locked too. Anyone nearby could then use her. */
    var locked: Boolean get() = around.setting("hands_free_locked") == "1"; set(v) = around.set("hands_free_locked", if (v) "1" else "0")

    private val background = CoroutineScope(scope.coroutineContext + Dispatchers.IO)
    private val one = Mutex()  // an old loop closes its microphone before a new one opens it
    private val holding = MutableStateFlow(false)
    @Volatile private var loop: Job? = null

    private class Ask(val phrases: List<Phrase>, val until: Long, val heard: (String?) -> Unit) { val open = AtomicBoolean(true) }
    private val ask = AtomicReference<Ask?>()
    @Volatile private var askedUntil = 0L  // one answer often leads to another question, so the microphone stays open for a moment

    private var busyUntil = 0L
    private var avoid = ""        // a headset whose microphone failed, left alone for a while
    private var avoidUntil = 0L

    /** What the user needs to judge it on their own phone. [empty] are the wakes after which nobody said anything. */
    data class Tally(val since: Instant, val battery: Int, val woken: Int = 0, val empty: Int = 0)
    val tally = MutableStateFlow<Tally?>(null)

    override val on get() = enabled && loop?.isActive == true
    override val hears get() = on && state.value.step == Step.LISTENING

    private fun now() = System.nanoTime() / 1_000_000

    /** Only from a tap while Molly is on screen. Returns what went wrong, or null. */
    suspend fun turnOn(): String? {
        if (!around.mayRecord) return NO_PERMISSION
        try { withContext(Dispatchers.IO) { source.open(WAKE)?.close() } ?: return MISSING } catch (e: CancellationException) { throw e } catch (e: Exception) {
            around.log("No wake phrase listener", e)
            return "The wake phrase listener couldn't start on this phone."
        }
        enabled = true
        return begin()
    }

    /** Starts if the user has it on: when Molly is opened, or when Android starts its chosen assistant. */
    fun begin(): String? {
        if (!enabled || loop?.isActive == true) return null
        if (!around.mayRecord) { refused(NO_PERMISSION); return NO_PERMISSION }
        state.value = State()  // an earlier problem is over, and the notification shows this first
        return try { around.start(); null } catch (e: RuntimeException) {
            around.log("Hands-free can't start now", e)
            refused(REFUSED)
            REFUSED
        }
    }

    fun refused(why: String) { state.value = State(Step.PROBLEM, note = why); around.tell(why) }

    fun turnOff() {
        enabled = false
        if (state.value.step == Step.ACTIVE) around.dropRequest()
        around.stop()
        stopped()
    }

    /** The service is up. */
    fun running() {
        if (loop?.isActive == true) return
        tally.value = Tally(Instant.now(), around.battery)
        loop = background.launch { one.withLock { try { listen() } finally { state.value = State() } } }
    }

    /** The service has gone. */
    fun stopped() {
        loop?.cancel()
        ask.getAndSet(null)?.let { finish(it, null) }
        if (loop?.isCompleted != false) state.value = State()  // otherwise the loop says so once its microphone is closed
    }

    override fun listenFor(phrases: List<Phrase>, seconds: Int, heard: (String?) -> Unit): Boolean {
        if (!on) return false
        val mine = Ask(phrases, now() + seconds * 10 * tick, heard)
        ask.getAndSet(mine)?.let { finish(it, null) }
        return on || !ask.compareAndSet(mine, null)  // false if it was switched off in between
    }

    override fun stopListeningFor() { ask.getAndSet(null)?.open?.set(false) }

    private fun finish(a: Ask, id: String?) {
        askedUntil = now() + 10 * tick
        background.launch(main) { if (a.open.getAndSet(false)) a.heard(id) }
    }

    private fun expire() { ask.get()?.let { if (it.until < now() && ask.compareAndSet(it, null)) finish(it, null) } }
    private val asked get() = ask.get() != null || now() < askedUntil

    private suspend fun listen() {
        var wait = 5 * tick
        while (true) {
            currentCoroutineContext().ensureActive()
            expire()
            val why = busy() ?: closed()
            if (why != null) { state.value = why; delay(2 * tick); continue }
            val (mic, note) = pick()
            try {
                val woken = hear(mic, note)
                wait = 5 * tick
                if (woken) woken()
            } catch (e: CancellationException) { throw e } catch (e: Missing) {
                around.tell(MISSING)
                enabled = false
                around.stop()
                ask.getAndSet(null)?.let { finish(it, null) }
                return
            } catch (e: Exception) {
                around.log("Microphone", e)
                if (mic.headset) { avoid = mic.key; avoidUntil = now() + 300 * tick; continue }
                state.value = State(Step.PROBLEM, note = "The microphone isn't working right now. Trying again.")
                delay(wait)
                wait = (wait * 2).coerceAtMost(150 * tick)
            }
        }
    }

    /**
     * Molly's own turn: she must not hear herself, and the phone's speech recognition needs the microphone. Phrases
     * someone asked for are still listened for while she speaks, so that she can be stopped.
     */
    private fun busy(): State? {
        if (around.paused) return State(Step.WAITING, note = "Molly is paused.")
        val talking = around.talking
        if (talking) busyUntil = now() + 12 * tick
        else if (now() >= busyUntil) return null
        return if (asked && !around.hearing) null else State(Step.ACTIVE)
    }

    private fun closed(): State? = when {
        mics.inCall -> State(Step.WAITING, note = "Not listening during a call.")
        !asked && !locked && around.phoneLocked -> State(Step.WAITING, note = "Not listening while the phone is locked.")
        else -> null
    }

    private fun pick(): Pair<Mics.Mic, String> {
        val (mic, note) = mics.pick(now() < busyUntil)
        return if (mic.headset && mic.key == avoid && now() < avoidUntil) Mics.PHONE to "The microphone on ${mic.name} wouldn't open, so this phone's is used for now."
        else mic to note
    }

    private class Missing : Exception()
    private fun spotter(a: Ask?) = source.open(a?.phrases ?: WAKE) ?: throw Missing()

    /** Listens with one microphone until "Hey Molly" is heard (true) or something changes (false). */
    private suspend fun hear(mic: Mics.Mic, note: String): Boolean {
        var mine = ask.get()
        var spotter = spotter(mine)
        try {
            holding.value = true
            mics.open(mic).use { sound ->
                var n = 0
                while (true) {
                    val samples = sound.read()
                    currentCoroutineContext().ensureActive()
                    val id = spotter.hear(samples)
                    if (id != null) { if (mine == null) return true else if (ask.compareAndSet(mine, null)) finish(mine, id) }
                    if (n % 2 == 0) state.value = when {
                        sound.silenced -> State(Step.WAITING, sound.name, "Another app is using the microphone, so Molly can't hear.")
                        // A headset takes a moment to connect, so this waits two seconds.
                        n > 20 && sound.name != mic.name -> State(Step.LISTENING, sound.name, "Android isn't using the microphone on ${mic.name}.", loudness(samples))
                        else -> State(Step.LISTENING, sound.name, note, loudness(samples))
                    }
                    n++
                    expire()
                    if (busy() != null || n % 5 == 0 && closed() != null || n % 10 == 0 && pick().first != mic) return false
                    val next = ask.get()
                    if (next !== mine) { mine = next; spotter.close(); spotter = spotter(next) }
                }
            }
        } finally { holding.value = false; spotter.close() }
        @Suppress("UNREACHABLE_CODE") return false
    }

    /** The microphone is free again, so the ordinary voice request takes over. */
    private suspend fun woken() {
        val isLocked = around.phoneLocked
        if (isLocked && !locked) return
        tally.update { it?.copy(woken = it.woken + 1) }
        state.value = State(Step.ACTIVE)
        around.beep()
        withContext(main) { if (enabled) around.takeRequest(isLocked) }
        withTimeoutOrNull(30 * tick) { while (!around.talking) delay(tick / 2) } ?: return  // it couldn't listen
        while (around.hearing) delay(tick)
        if (around.nothingHeard) tally.update { it?.copy(empty = it.empty + 1) }
    }

    /** Something else in Molly needs the microphone, and it is still open here. */
    val holds get() = holding.value
    /** Waits until it is closed, which takes about a tenth of a second once [Surroundings.hearing] is true. */
    suspend fun letGo() { withTimeoutOrNull(10 * tick) { holding.first { !it } } }

    /** Opens the chosen microphone for ten seconds to show its level, without listening for anything. */
    suspend fun test(show: (State) -> Unit) = withContext(Dispatchers.IO) {
        if (!around.mayRecord) return@withContext show(State(Step.PROBLEM, note = NO_PERMISSION))
        one.withLock {
            val (mic, note) = mics.pick(false)
            try {
                holding.value = true
                mics.open(mic).use { sound ->
                    for (n in 1..100) {
                        val samples = sound.read()
                        currentCoroutineContext().ensureActive()
                        show(State(Step.LISTENING, sound.name, if (sound.silenced) "Another app is using the microphone." else note, loudness(samples)))
                        if (around.paused || around.talking || mics.inCall) break
                    }
                }
                show(State())
            } catch (e: CancellationException) { throw e } catch (e: Exception) {
                around.log("Microphone test", e)
                show(State(Step.PROBLEM, note = "The microphone on ${mic.name} wouldn't open."))
            } finally { holding.value = false }
        }
    }

    /** In words, for judging battery use and false wakes. */
    fun summary(): String {
        val t = tally.value ?: return ""
        val minutes = Duration.between(t.since, Instant.now()).toMinutes()
        return "On for ${minutes / 60} h ${minutes % 60} min. Woken ${t.woken} times, ${t.empty} of them with nothing said after. " +
            "Battery ${t.battery}% then, ${around.battery}% now, for the whole phone." + around.degrees?.let { " The battery is at $it °C." }.orEmpty()
    }

    companion object {
        val WAKE = listOf(Phrase("wake", "hey molly"))
        const val NO_PERMISSION = "Molly needs permission to use the microphone."
        const val MISSING = "This build of Molly doesn't contain the wake phrase listener."
        const val REFUSED = "Android didn't let Molly start listening. Open her to start again."
    }
}
