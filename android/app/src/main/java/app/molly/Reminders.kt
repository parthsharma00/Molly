package app.molly

import android.Manifest
import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import java.time.Duration
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId

/** Fires reminders with Android's alarm clock, so they work with the app closed and with no network. */
class Reminders(private val context: Context, private val store: Store, private val control: Control) {
    private val notifications = context.getSystemService(NotificationManager::class.java)

    init {
        notifications.createNotificationChannel(NotificationChannel("reminders", "Reminders", NotificationManager.IMPORTANCE_HIGH))
        notifications.createNotificationChannel(NotificationChannel("answers", "Answers from Windows", NotificationManager.IMPORTANCE_DEFAULT))
        notifications.createNotificationChannel(NotificationChannel("molly", "Updates to Molly", NotificationManager.IMPORTANCE_DEFAULT))
    }

    /** Fires whatever is due and sets the next alarm. While paused, due reminders wait for Resume. */
    @Synchronized fun run(): Int {
        var fired = 0
        if (!control.paused.value) for (due in store.reminders().filter { it.text("due_at") <= nowIso() }) {
            val now = Instant.now()
            val reminder = store.transaction {  // read again: it may have just been handled on Windows
                store.get("reminder", due.text("id"))?.takeIf { it["deleted_at"] == null && it["status"] == "pending" && it.text("due_at") <= iso(now) }?.also { r ->
                    val next = r["repeat"]?.let { nextOccurrence(local(r.text("due_at")), it, LocalDateTime.now()).atZone(ZoneId.systemDefault()).toInstant() }
                    if (next != null) store.update("reminder", r.text("id"), "fired_at" to iso(now), "due_at" to iso(next))
                    else store.update("reminder", r.text("id"), "fired_at" to iso(now), "status" to "fired")
                    store.log("reminder", "Reminded you: ${r["text"]}")
                }
            } ?: continue
            val late = Duration.between(Instant.parse(reminder.text("due_at")), now).seconds > 120
            show("reminders", reminder.text("id").hashCode(), "Reminder", reminder.text("text") +
                if (late) " (this was due ${friendly(reminder.text("due_at"))})" else "")
            fired++
        }
        schedule()
        return fired
    }

    private fun schedule() {
        val alarms = context.getSystemService(AlarmManager::class.java)
        val intent = PendingIntent.getBroadcast(context, 1, Intent(context, AlarmReceiver::class.java), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val next = store.reminders().map { it.text("due_at") }.firstOrNull { it > nowIso() }
        if (next == null) alarms.cancel(intent)
        else alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, Instant.parse(next).toEpochMilli(), intent)
    }

    fun answered(job: Row) = show("answers", job.text("id").hashCode(),
        if (job["status"] == "done") "Windows answered" else "Windows couldn't finish", job.text("result").ifEmpty { job.text("request") })

    /** About Molly herself, such as a finished update. */
    fun news(title: String, text: String) = show("molly", NEWS, title, text)
    fun clearNews() = notifications.cancel(NEWS)

    private companion object { const val NEWS = 1 }

    private fun show(channel: String, id: Int, title: String, text: String) {
        if (context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED &&
            android.os.Build.VERSION.SDK_INT >= 33) return
        val open = PendingIntent.getActivity(context, 0, Intent(context, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        notifications.notify(id, NotificationCompat.Builder(context, channel).setSmallIcon(R.drawable.ic_notification).setContentTitle(title)
            .setContentText(text).setStyle(NotificationCompat.BigTextStyle().bigText(text)).setContentIntent(open).setAutoCancel(true)
            .setCategory(if (channel == "reminders") NotificationCompat.CATEGORY_REMINDER else NotificationCompat.CATEGORY_MESSAGE)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE).build())
    }
}

/** An alarm went off, or the phone restarted, or its clock changed. */
class AlarmReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext as MollyApp
        val pending = goAsync()
        app.scope.launch {
            try {
                if (intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) app.update.replaced()
                if (app.reminders.run() > 0) {
                    app.link.kick()
                    withTimeoutOrNull(8_000) { app.link.sync() }  // so Windows doesn't remind you as well
                }
            } finally { pending.finish() }
        }
    }
}
