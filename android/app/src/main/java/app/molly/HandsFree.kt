package app.molly

import android.Manifest
import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioManager
import android.media.ToneGenerator
import android.os.BatteryManager
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.IOException
import java.time.Duration
import java.time.Instant

/**
 * Listens for "Hey Molly" when the user has switched it on. Android keeps its low-power listening hardware for apps that
 * come with the phone, so this keeps the microphone open in a service that Android always shows. The sound goes through
 * the [Spotter] a tenth of a second at a time and is then gone: it is never stored or sent.
 */
class HandsFree(private val app: MollyApp, private val mics: Mics, private val source: SpotterSource) : Ears {
    enum class Step { OFF, LISTENING, ACTIVE, WAITING, PROBLEM }
    data class State(val step: Step = Step.OFF, val mic: String = "", val note: String = "", val level: Float = 0f)
    val state = MutableStateFlow(State())

    var enabled: Boolean get() = app.store.meta("hands_free") == "1"; private set(v) = app.store.setMeta("hands_free", if (v) "1" else "0")
    /** Answer "Hey Molly" while the phone is locked too. Anyone nearby could then use her. */
    var locked: Boolean get() = app.store.meta("hands_free_locked") == "1"; set(v) = app.store.setMeta("hands_free_locked", if (v) "1" else "0")

    private val background = CoroutineScope(app.scope.coroutineContext + Dispatchers.IO)
    private var loop: Job? = null
    private class Ask(val phrases: List<Phrase>, val until: Long, val heard: (String?) -> Unit)
    @Volatile private var ask: Ask? = null

    // What the user needs to judge it on their own phone
    data class Day(val since: Instant, val battery: Int, val woken: Int)
    val day = MutableStateFlow<Day?>(null)

    override val on get() = enabled && loop?.isActive == true

    /** Only from a tap while Molly is on screen, or from Android starting its chosen assistant. */
    fun turnOn(): String? {
        if (app.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) return "Molly needs permission to use the microphone."
        try { source.open(WAKE)?.close() ?: return "This build of Molly doesn't contain the wake phrase listener." } catch (e: RuntimeException) {
            Log.w("Molly", "No spotter", e)
            return "The wake phrase listener couldn't start on this phone."
        }
        enabled = true
        return begin()
    }

    /** Starts again after a restart, if the user had it on. */
    fun begin(): String? {
        if (!enabled || loop?.isActive == true) return null
        return try { ContextCompat.startForegroundService(app, Intent(app, HandsFreeService::class.java)); null } catch (e: RuntimeException) {
            Log.i("Molly", "Hands-free can't start now: $e")
            state.value = State(Step.PROBLEM, note = "Android only lets Molly start listening while she is open.")
            app.reminders.news("Hands-free is off", "Open Molly to start listening for Hey Molly again.")
            "Android didn't let Molly start listening. Open her, then try again."
        }
    }

    fun turnOff() {
        enabled = false
        app.stopService(Intent(app, HandsFreeService::class.java))
        stopped()
    }

    fun running() {
        if (loop?.isActive == true) return
        day.value = Day(Instant.now(), battery(), 0)
        loop = background.launch { listen() }
    }

    fun stopped() {
        loop?.cancel()
        loop = null
        ask?.also { ask = null }?.heard?.invoke(null)
        state.value = State()
    }

    override fun listenFor(phrases: List<Phrase>, seconds: Int, heard: (String?) -> Unit): Boolean {
        if (!on) return false
        ask?.heard?.invoke(null)
        ask = Ask(phrases, System.currentTimeMillis() + seconds * 1000L, heard)
        return true
    }

    override fun stopListeningFor() { ask = null }

    private suspend fun listen() {
        var wait = 500L
        while (currentCoroutineContext().isActive) {
            val now = ask
            if (now != null && now.until < System.currentTimeMillis()) { done(now, null); continue }
            val why = when {
                app.control.paused.value -> "Molly is paused."
                mics.inCall -> "Not listening during a call."
                else -> null
            }
            if (why != null) { state.value = State(Step.WAITING, note = why); delay(500); continue }
            try {
                val id = hearOne(now) ?: continue
                wait = 500
                if (now != null) done(now, id) else woken()
            } catch (e: IOException) {
                Log.i("Molly", "Microphone: ${e.message}")
                state.value = State(Step.PROBLEM, note = "${e.message}. Trying again.")
                delay(wait)
                wait = (wait * 2).coerceAtMost(15_000)
            }
        }
    }

    private fun done(a: Ask, id: String?) { if (ask === a) { ask = null; a.heard(id) } }

    /** Listens with one microphone for one set of phrases. Null means something changed, so look again. */
    private suspend fun hearOne(now: Ask?): String? {
        val (mic, note) = mics.pick()
        val spotter = source.open(now?.phrases ?: WAKE) ?: throw IOException("The wake phrase listener is missing")
        spotter.use {
            mics.open(mic).use { open ->
                var n = 0
                while (true) {
                    currentCoroutineContext().ensureActive()
                    val samples = open.read()
                    spotter.hear(samples)?.let { return it }
                    if (n++ % 2 == 0) state.value = State(Step.LISTENING, open.name, if (open.silenced) "Another app is using the microphone, so Molly can't hear." else note, loudness(samples))
                    if (ask !== now || now != null && now.until < System.currentTimeMillis()) return null
                    if (n % 10 == 0 && (app.control.paused.value || mics.inCall || mics.pick().first != mic)) return null
                }
            }
        }
        @Suppress("UNREACHABLE_CODE") return null
    }

    /** "Hey Molly" was heard: the microphone is free again, so the ordinary voice request takes over. */
    private suspend fun woken() {
        val keyguard = app.getSystemService(KeyguardManager::class.java)
        if (keyguard.isDeviceLocked && !locked) return
        day.update { it?.copy(woken = it.woken + 1) }
        state.update { it.copy(step = Step.ACTIVE, level = 0f, note = "") }
        try { ToneGenerator(AudioManager.STREAM_MUSIC, 60).apply { startTone(ToneGenerator.TONE_PROP_BEEP, 120); delay(180); release() } } catch (_: RuntimeException) {}
        withContext(Dispatchers.Main) {
            // The panel shows what was heard. Android lets only its chosen assistant open one from the background.
            if (keyguard.isDeviceLocked || !MollyInteractionService.show(app)) app.voice.listen()
        }
        var quiet = 0
        var left = 600  // a minute at most, then listen for the phrase again
        while (quiet < 12 && left-- > 0) {
            delay(100)
            val v = app.voice.state.value
            val busy = v.listening || v.working || v.speaking || app.assistant.writing.value != null
            quiet = if (busy) 0 else quiet + 1
        }
    }

    fun battery() = app.getSystemService(BatteryManager::class.java).getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)

    /** In words, for judging battery use and false wakes. */
    fun summary(): String {
        val d = day.value ?: return ""
        val minutes = Duration.between(d.since, Instant.now()).toMinutes()
        val warm = app.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0)?.div(10)
        return "On for ${minutes / 60} h ${minutes % 60} min. Woken ${d.woken} times. Battery ${d.battery}% then, ${battery()}% now, for the whole phone. It is at $warm °C."
    }

    companion object { val WAKE = listOf(Phrase("wake", "hey molly")) }
}

/** Keeps the microphone allowed while Molly isn't on screen. Android shows its notification and its green dot. */
class HandsFreeService : Service() {
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val app = application as MollyApp
        if (intent?.action == OFF) { app.handsFree.turnOff(); return START_NOT_STICKY }
        try {
            startForeground(ID, notification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } catch (e: RuntimeException) {  // the permission was taken away, or Android says not now
            Log.w("Molly", "Hands-free was refused", e)
            app.reminders.news("Hands-free is off", "Open Molly to start listening for Hey Molly again.")
            stopSelf()
            return START_NOT_STICKY
        }
        app.handsFree.running()
        return START_NOT_STICKY
    }

    override fun onDestroy() { (application as MollyApp).handsFree.stopped(); super.onDestroy() }

    private fun notification(): Notification {
        getSystemService(NotificationManager::class.java).createNotificationChannel(NotificationChannel("hands_free", "Listening for Hey Molly", NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(this, 2, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val off = PendingIntent.getService(this, 3, Intent(this, HandsFreeService::class.java).setAction(OFF), PendingIntent.FLAG_IMMUTABLE)
        return NotificationCompat.Builder(this, "hands_free").setSmallIcon(R.drawable.ic_notification).setContentTitle("Listening for Hey Molly")
            .setContentText("The microphone is on. Nothing is recorded or sent.").setContentIntent(open).setOngoing(true)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE).addAction(0, "Turn off", off).build()
    }

    private companion object { const val ID = 7; const val OFF = "app.molly.HANDS_FREE_OFF" }
}
