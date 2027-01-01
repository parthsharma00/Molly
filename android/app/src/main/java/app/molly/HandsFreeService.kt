package app.molly

import android.Manifest
import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioManager
import android.media.ToneGenerator
import android.os.BatteryManager
import android.os.IBinder
import android.service.voice.VoiceInteractionService
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

/** The phone, as [HandsFree] sees it. */
class PhoneSurroundings(private val app: MollyApp) : Surroundings {
    private val keyguard = app.getSystemService(KeyguardManager::class.java)
    private val notifications = app.getSystemService(NotificationManager::class.java)
    override fun setting(key: String) = app.store.meta(key)
    override fun set(key: String, value: String) = app.store.setMeta(key, value)
    override val mayRecord get() = app.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
    override val paused get() = app.control.paused.value
    override val phoneLocked get() = keyguard.isDeviceLocked
    override val hearing get() = app.voice.state.value.let { it.listening || it.working }
    override val talking get() = hearing || app.voice.state.value.speaking || app.assistant.writing.value != null
    override val battery get() = app.getSystemService(BatteryManager::class.java).getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
    override val degrees get() = app.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0)?.div(10)
    override fun start() { ContextCompat.startForegroundService(app, Intent(app, HandsFreeService::class.java)) }
    override fun stop() { app.mainExecutor.execute { if (!app.handsFree.enabled) HandsFreeService.current?.stopSelf() } }

    override fun beep() {
        if (app.voice.silent) return
        try {
            val tone = ToneGenerator(AudioManager.STREAM_MUSIC, 60)
            try { tone.startTone(ToneGenerator.TONE_PROP_BEEP, 120); Thread.sleep(180) } finally { tone.release() }
        } catch (_: RuntimeException) {}  // no sound output is free
    }

    /** The panel shows what was heard. Android lets only its chosen assistant open one from the background. */
    override fun takeRequest(locked: Boolean) { if (locked || !MollyInteractionService.show(app)) app.voice.listen() }
    override fun dropRequest() = app.voice.cancel()
    override val nothingHeard get() = app.voice.state.value.let { it.heard.isEmpty() && it.problem.isNotEmpty() }

    override fun tell(text: String) {
        HandsFreeService.channel(notifications)
        val open = PendingIntent.getActivity(app, 2, Intent(app, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        notifications.notify(HandsFreeService.TOLD, NotificationCompat.Builder(app, HandsFreeService.CHANNEL).setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("Hands-free isn't listening").setContentText(text).setContentIntent(open).setAutoCancel(true).build())
    }

    override fun log(text: String, e: Exception) { Log.i("Molly", text, e) }
}

/** Keeps the microphone allowed while Molly isn't on screen. Android shows its notification and its green dot. */
class HandsFreeService : Service() {
    private val scope = MainScope()
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val hands = (application as MollyApp).handsFree
        if (intent?.action == OFF) { hands.turnOff(); stopSelf(); return START_NOT_STICKY }
        try {
            startForeground(ID, notification(hands.state.value), ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } catch (e: RuntimeException) {  // the permission was taken away, or Android says not now
            Log.w("Molly", "Hands-free was refused", e)
            hands.refused(HandsFree.REFUSED)
            stopSelf()
            return START_NOT_STICKY
        }
        // Android crashes an app that stops a service before it has shown its notification, so an early "off" is obeyed here.
        if (!hands.enabled) { stopSelf(); return START_NOT_STICKY }
        val notifications = getSystemService(NotificationManager::class.java)
        notifications.cancel(TOLD)
        if (current !== this) {
            current = this
            scope.launch {
                hands.state.map { it.copy(level = 0f) }.distinctUntilChanged().collect { if (it.step != HandsFree.Step.OFF) notifications.notify(ID, notification(it)) }
            }
        }
        hands.running()
        return START_NOT_STICKY  // Android wouldn't give a restarted service the microphone
    }

    override fun onDestroy() {
        scope.cancel()
        if (current === this) { current = null; (application as MollyApp).handsFree.stopped() }
        super.onDestroy()
    }

    private fun notification(state: HandsFree.State): Notification {
        channel(getSystemService(NotificationManager::class.java))
        val open = PendingIntent.getActivity(this, 2, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val off = PendingIntent.getService(this, 3, Intent(this, HandsFreeService::class.java).setAction(OFF), PendingIntent.FLAG_IMMUTABLE)
        val (title, text) = when (state.step) {
            HandsFree.Step.OFF -> "Hands-free is starting" to ""
            HandsFree.Step.LISTENING -> "Listening for Hey Molly" to "Microphone: ${state.mic}. Nothing is recorded or sent."
            HandsFree.Step.ACTIVE -> "Busy for a moment" to ""
            else -> "Hands-free can't hear right now" to state.note
        }
        return NotificationCompat.Builder(this, CHANNEL).setSmallIcon(R.drawable.ic_notification).setContentTitle(title)
            .setContentText(text).setContentIntent(open).setOngoing(true).setOnlyAlertOnce(true)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE).addAction(0, "Turn off", off).build()
    }

    companion object {
        /** Set once the notification is showing, so it is safe to stop. Main thread only. */
        var current: HandsFreeService? = null; private set
        const val CHANNEL = "hands_free"
        const val ID = 7
        const val TOLD = 8
        const val OFF = "app.molly.HANDS_FREE_OFF"
        fun channel(n: NotificationManager) = n.createNotificationChannel(NotificationChannel(CHANNEL, "Listening for Hey Molly", NotificationManager.IMPORTANCE_LOW))
    }
}

/** After a restart or an update. Android starts its chosen assistant by itself, and otherwise Molly has to be opened. */
class HandsFreeReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        val app = context.applicationContext as MollyApp
        val hands = app.handsFree
        if (hands.enabled && !hands.on && !app.onScreen && !VoiceInteractionService.isActiveService(context, ComponentName(context, MollyInteractionService::class.java)))
            hands.refused("Open Molly to start listening for Hey Molly again.")
    }
}
