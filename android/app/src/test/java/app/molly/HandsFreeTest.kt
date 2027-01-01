package app.molly

import kotlinx.coroutines.*
import org.junit.After
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger

/** The listening rules, with a pretend phone, microphone and phrase listener, ten times faster than real life. */
class HandsFreeTest {
    private val main = Executors.newSingleThreadExecutor { Thread(it, "pretend main") }.asCoroutineDispatcher()
    private val job = SupervisorJob()
    private val phone = Mics.PHONE
    private val headset = Mics.Mic("bt:Buds", "Buds", true)

    private inner class Around : Surroundings {
        val settings = ConcurrentHashMap<String, String>()
        override fun setting(key: String) = settings[key]
        override fun set(key: String, value: String) { settings[key] = value }
        @Volatile override var mayRecord = true
        @Volatile override var paused = false
        @Volatile override var phoneLocked = false
        @Volatile override var hearing = false
        @Volatile var speaking = false
        override val talking get() = hearing || speaking
        override val battery = 80
        override val degrees: Int? = null
        @Volatile var refuses = false
        @Volatile var running = false
        @Volatile var stepAtStart: HandsFree.Step? = null
        override fun start() { stepAtStart = hands.state.value.step; if (refuses) throw IllegalStateException("not now"); running = true; hands.running() }
        override fun stop() { running = false }
        override fun beep() { beeps++; openAtBeep = open.get() }
        @Volatile var beeps = 0
        @Volatile var openAtBeep = -1
        val requests = CopyOnWriteArrayList<Boolean>()
        override fun takeRequest(locked: Boolean) { hearing = true; requests += locked }
        @Volatile var dropped = 0
        override fun dropRequest() { dropped++; hearing = false }
        @Volatile override var nothingHeard = false
        val told = CopyOnWriteArrayList<String>()
        override fun tell(text: String) { told += text }
        override fun log(text: String, e: Exception) = Unit
    }

    private val open = AtomicInteger()
    private val most = AtomicInteger()
    private val opened = CopyOnWriteArrayList<Mics.Mic>()
    private inner class Microphone : Microphones {
        @Volatile var mic = phone
        @Volatile var bad: Mics.Mic? = null
        @Volatile var breaks = false
        @Volatile var routed: String? = null
        @Volatile var silent = false
        override fun pick(own: Boolean) = mic to ""
        @Volatile override var inCall = false
        override fun open(mic: Mics.Mic): Sound {
            if (mic == bad) throw IOException("no")
            opened += mic
            most.accumulateAndGet(open.incrementAndGet(), ::maxOf)
            return object : Sound {
                override val name get() = routed ?: mic.name
                override val silenced get() = silent
                override fun read(): FloatArray { Thread.sleep(3); if (breaks) throw IllegalStateException("gone"); return FloatArray(1600) { 0.1f } }
                override fun close() { open.decrementAndGet() }
            }
        }
    }

    private val spotters = AtomicInteger()
    @Volatile private var heardNow: String? = null
    @Volatile private var phrases = emptyList<String>()
    @Volatile private var inBuild = true
    private val source = SpotterSource { wanted ->
        if (!inBuild) null else object : Spotter {
            init { spotters.incrementAndGet(); phrases = wanted.map { it.id } }
            override fun hear(samples: FloatArray) = heardNow?.takeIf { id -> wanted.any { it.id == id } }?.also { heardNow = null }
            override fun close() { spotters.decrementAndGet() }
        }
    }

    private val around = Around()
    private val mics = Microphone()
    private val hands = HandsFree(around, mics, source, CoroutineScope(job), main, tick = 10)

    @After fun nothingIsLeftOpen() {
        hands.turnOff()
        until("the microphone is closed") { open.get() == 0 && spotters.get() == 0 && hands.state.value.step == HandsFree.Step.OFF }
        assertTrue("never two microphones at once", most.get() <= 1)
        job.cancel(); main.close()
    }

    private fun until(what: String, check: () -> Boolean) {
        val end = System.nanoTime() + 5_000_000_000
        while (!check()) { if (System.nanoTime() > end) fail("Waited for: $what. State: ${hands.state.value}"); Thread.sleep(2) }
    }
    private fun on() { assertNull(runBlocking { hands.turnOn() }); listening() }
    private fun listening() = until("listening") { hands.state.value.step == HandsFree.Step.LISTENING && open.get() == 1 }
    private fun waiting(note: String) = until(note) { note in hands.state.value.note && hands.state.value.step == HandsFree.Step.WAITING && open.get() == 0 }

    @Test fun staysOffWithoutTheListenerOrPermission() {
        inBuild = false
        assertEquals(HandsFree.MISSING, runBlocking { hands.turnOn() })
        inBuild = true; around.mayRecord = false
        assertEquals(HandsFree.NO_PERMISSION, runBlocking { hands.turnOn() })
        assertFalse(hands.enabled); assertFalse(hands.on); assertTrue(opened.isEmpty())
    }

    @Test fun androidSaysNo() {
        around.refuses = true
        assertEquals(HandsFree.REFUSED, runBlocking { hands.turnOn() })
        assertEquals(HandsFree.Step.PROBLEM, hands.state.value.step)
        assertEquals(1, around.told.size)
        around.refuses = false
        assertNull(hands.begin()); listening()
        assertEquals("the old problem isn't shown", HandsFree.Step.OFF, around.stepAtStart)
    }

    @Test fun permissionTakenAway() {
        on(); hands.stopped(); around.mayRecord = false
        assertEquals(HandsFree.NO_PERMISSION, hands.begin())
        assertFalse(hands.on)
    }

    @Test fun listenerMissingAfterAnUpdate() {
        around.set("hands_free", "1"); inBuild = false
        hands.begin()
        until("switched off") { !hands.enabled && !around.running && around.told.contains(HandsFree.MISSING) }
        assertTrue(opened.isEmpty())
    }

    @Test fun wakesAndHandsOverTheMicrophone() {
        on(); heardNow = "wake"
        until("a request") { around.requests.size == 1 }
        assertEquals(0, around.openAtBeep)
        assertEquals(listOf(false), around.requests)
        Thread.sleep(50)
        assertEquals("closed while the request is heard", 0, open.get())
        around.hearing = false
        listening()
        assertEquals(1, hands.tally.value!!.woken); assertEquals(0, hands.tally.value!!.empty)
    }

    @Test fun countsAWakeWithNothingAfterIt() {
        on(); heardNow = "wake"
        until("a request") { around.requests.size == 1 }
        Thread.sleep(50)  // as long as hearing takes at least
        around.nothingHeard = true; around.hearing = false
        until("counted") { hands.tally.value!!.empty == 1 }
    }

    @Test fun doesNotListenToMolly() {
        on(); around.speaking = true
        until("closed") { open.get() == 0 && hands.state.value.step == HandsFree.Step.ACTIVE }
        heardNow = "wake"; Thread.sleep(50)
        assertTrue(around.requests.isEmpty())
        heardNow = null; around.speaking = false
        listening()
    }

    @Test fun givesWayToAManualRequest() {
        on(); around.hearing = true
        runBlocking { hands.letGo() }
        assertFalse(hands.holds); assertEquals(0, open.get())
    }

    @Test fun lockedPhone() {
        on(); around.phoneLocked = true
        waiting("locked")
        heardNow = "wake"; Thread.sleep(50)
        assertTrue(around.requests.isEmpty()); assertEquals(0, around.beeps); assertEquals(0, hands.tally.value!!.woken)
        heardNow = null; hands.locked = true
        listening(); heardNow = "wake"
        until("a request") { around.requests.size == 1 }
        assertEquals(listOf(true), around.requests)
    }

    @Test fun lockedBetweenHearingAndOpening() {
        on(); around.phoneLocked = true; heardNow = "wake"
        waiting("locked")
        assertTrue(around.requests.isEmpty())
    }

    @Test fun pauseAndCalls() {
        on(); around.paused = true; waiting("paused")
        around.paused = false; listening()
        mics.inCall = true; waiting("call")
        mics.inCall = false; listening()
    }

    @Test fun anotherAppHasTheMicrophone() {
        on(); mics.silent = true
        until("said so") { hands.state.value.step == HandsFree.Step.WAITING && "Another app" in hands.state.value.note }
        mics.silent = false; listening()
    }

    @Test fun headsetComesAndGoes() {
        on(); mics.mic = headset
        until("headset") { hands.state.value.mic == "Buds" }
        mics.mic = phone
        until("phone") { hands.state.value.mic == phone.name }
        assertEquals(listOf(phone, headset, phone), opened)
    }

    @Test fun brokenHeadsetFallsBackAndIsTriedAgain() {
        mics.mic = headset; mics.bad = headset
        on()
        assertEquals(phone.name, hands.state.value.mic)
        assertTrue("Buds" in hands.state.value.note)
        mics.bad = null
        until("headset again") { hands.state.value.mic == "Buds" }
    }

    @Test fun saysWhenAndroidUsesAnotherMicrophone() {
        mics.mic = headset; mics.routed = phone.name
        on()
        until("said so") { hands.state.value.mic == phone.name && "Buds" in hands.state.value.note }
    }

    @Test fun microphoneFails() {
        on(); mics.breaks = true
        until("problem") { hands.state.value.step == HandsFree.Step.PROBLEM }
        mics.breaks = false; listening()
    }

    private val answers = CopyOnWriteArrayList<String?>()
    private fun ask(vararg ids: String, seconds: Int = 30) = hands.listenFor(ids.map { Phrase(it, it) }, seconds) {
        assertTrue(Thread.currentThread().name.startsWith("pretend main")); answers += it
    }

    @Test fun asksOnceAndGoesBack() {
        assertFalse(ask("yes")); on()
        assertTrue(ask("yes", "no"))
        until("phrases") { phrases == listOf("yes", "no") }
        heardNow = "no"
        until("an answer") { answers.size == 1 }
        until("wake phrase again") { phrases == listOf("wake") }
        assertEquals(listOf("no"), answers.toList())
        assertEquals("the microphone stayed open", 1, opened.size)
        assertTrue(around.requests.isEmpty())
    }

    @Test fun askTimesOut() {
        on(); ask("yes", seconds = 1)
        until("time") { answers.size == 1 }
        heardNow = "yes"; Thread.sleep(50)
        assertEquals(listOf(null), answers.toList())
    }

    @Test fun askIsReplacedCancelledOrEnded() {
        on(); ask("one"); ask("two")
        until("replaced") { answers.size == 1 }
        hands.stopListeningFor(); Thread.sleep(50)
        assertEquals(listOf(null), answers.toList())
        ask("three"); hands.turnOff()
        until("ended") { answers.size == 2 }
        Thread.sleep(50)
        assertEquals(listOf(null, null), answers.toList())
        assertFalse(ask("four"))
    }

    @Test fun askWorksWhileLockedAndWhileMollySpeaks() {
        on(); around.phoneLocked = true; waiting("locked")
        around.speaking = true
        ask("cancel")
        until("phrases") { phrases == listOf("cancel") && open.get() == 1 }
        heardNow = "cancel"
        until("an answer") { answers.toList() == listOf("cancel") }
        around.speaking = false
        waiting("locked")
    }

    @Test fun offDuringARequest() {
        on(); heardNow = "wake"
        until("a request") { around.requests.size == 1 }
        hands.turnOff()
        assertEquals(1, around.dropped)
        assertFalse(hands.on)
    }

    @Test fun offAndOnQuickly() {
        on()
        repeat(20) { hands.turnOff(); assertNull(runBlocking { hands.turnOn() }); if (it % 3 == 0) Thread.sleep(4) }
        listening()
    }

    @Test fun offWhileWaking() = repeat(20) {
        on(); heardNow = "wake"; Thread.sleep(it % 7L)
        hands.turnOff(); heardNow = null
        Thread.sleep(15); around.hearing = false
        until("closed") { open.get() == 0 }
    }

    @Test fun testShowsTheLevelAndCloses() {
        val seen = CopyOnWriteArrayList<HandsFree.State>()
        runBlocking { hands.test { seen += it } }
        assertEquals(101, seen.size)
        assertTrue(seen.first().level > 0.5f); assertEquals(HandsFree.Step.OFF, seen.last().step)
        mics.bad = phone
        runBlocking { hands.test { seen += it } }
        assertEquals(HandsFree.Step.PROBLEM, seen.last().step)
    }
}
