package app.molly

import android.Manifest
import android.annotation.SuppressLint
import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioManager
import android.net.Uri
import android.provider.ContactsContract
import android.provider.Settings
import android.telecom.TelecomManager
import android.telephony.TelephonyManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

// Incoming calls. The phone's own app stays in charge: Molly only says who is calling and, if asked, presses answer or decline.
//
// Why not Android's CallScreeningService: it can block or silence a call but can't answer one, its role would replace the
// caller ID app you use now, and it is only told about callers in your contacts if the app may read contacts anyway.
// Who called is never logged, stored or put in the activity list, because that list is shared with Windows.

/** BUSY is any call in progress, including one with a second call waiting. */
enum class CallState { IDLE, RINGING, BUSY }

/** What [CallFlow] needs from the phone, so that it can be tested without one. */
interface Phone {
    val state: CallState
    val announce: Boolean
    val answer: Boolean
    /** Molly is paused or silent, or can't be heard, or the phone is on silent, vibrate or Do Not Disturb. */
    val quiet: Boolean
    /** The ringtone is sounding. It stops as soon as you answer, before Android says that the call is no longer ringing. */
    val sounding: Boolean
    /** Looks in your contacts, then gives the name or null. */
    fun name(number: String, then: (String?) -> Unit)
    fun emergency(number: String): Boolean
    /** False when Android refused. True doesn't prove that it worked. */
    fun accept(): Boolean
    fun decline(): Boolean
}

/**
 * One incoming call, from ringing to done. Anything unexpected ends in doing nothing, and the phone just keeps ringing.
 * [say] tells whether all of it was spoken. Everything here runs on one thread, the main one. [after] runs something later.
 */
class CallFlow(private val phone: Phone, private val ears: Ears, private val say: (String, (Boolean) -> Unit) -> Unit,
               private val hush: () -> Unit, private val after: (Long, () -> Unit) -> Unit) {
    /** DONE: nothing more for this call. LEAVE: you are in a call, so new ones are left alone until it ends. */
    private enum class Phase { FREE, NAMING, ANNOUNCING, LISTENING, TELLING, CHECKING, DONE, LEAVE }
    private var phase = Phase.FREE
    private var number: String? = null
    private var step = 0
    private var call = 0

    /** [number] is null when Android didn't give it, and empty when the caller hid it. Android may tell us twice, once without it. */
    fun ringing(number: String?) {
        if (phase != Phase.FREE) {
            val known = this.number
            if (!number.isNullOrBlank() && !known.isNullOrBlank() && number != known) stop()  // two calls, and no way to choose between them
            else if (phase == Phase.NAMING && number != null && known.isNullOrBlank()) {
                this.number = number
                if (number.isNotBlank()) introduce()
            }
            return
        }
        when (phone.state) {
            CallState.IDLE -> return  // the news came late
            CallState.BUSY -> { phase = Phase.LEAVE; return }
            CallState.RINGING -> Unit
        }
        if (phone.quiet || !(phone.announce || phone.answer)) { phase = Phase.DONE; return }
        this.number = number
        go(Phase.NAMING)
        watch(++call)
        if (number.isNullOrBlank()) after(NUMBER_WAIT, mine(::introduce)) else introduce()
    }

    /** A call is in progress: this one was answered, or you are calling someone. */
    fun inCall() { close(); phase = Phase.LEAVE }

    /** No call any more. */
    fun ended() { close(); phase = Phase.FREE; number = null }

    /** Leave this call alone. */
    fun stop() { close(); if (phase != Phase.FREE && phase != Phase.LEAVE) phase = Phase.DONE }

    private fun introduce() {
        if (!still()) return stop()
        if (!phone.announce) return listen()
        go(Phase.ANNOUNCING)
        val n = number
        val at = step
        when {
            n == null -> announce("An unknown number")
            n.isBlank() || n in HIDDEN || n.none { it.isDigit() } -> announce("A private number")
            else -> phone.name(n) { name -> if (at == step) announce(name?.takeIf { it.isNotBlank() } ?: "An unknown number") }
        }
    }

    private fun announce(who: String) {
        if (!still()) return stop()
        val next = mine(::listen)
        val failed = mine(::stop)
        say("$who is calling.") { all -> if (all) next() else failed() }
        after(SPEECH_WAIT, next)
    }

    // The phrases are never spoken by Molly, or she could hear herself.
    private fun listen() {
        if (!still() || !phone.answer || !ears.on || number?.let(phone::emergency) == true) return stop()
        go(Phase.LISTENING)
        val at = step
        val started = ears.listenFor(listOf(Phrase("answer", "Molly answer"), Phrase("decline", "Molly decline")), LISTEN_SECONDS) { id ->
            if (at == step) when (id) { "answer" -> tell(true); "decline" -> tell(false); else -> stop() }
        }
        if (!started) stop()
    }

    /** Says what will happen, then leaves a moment to stop it. */
    private fun tell(accept: Boolean) {
        if (!still() || !phone.answer) return stop()
        if (!accept && !phone.sounding) return failed(false)
        go(Phase.TELLING)
        val rang = phone.sounding
        val at = step
        val started = ears.listenFor(listOf(Phrase("cancel", "Molly cancel")), CANCEL_SECONDS) { id ->
            if (at == step) { stop(); if (id == "cancel") say("Cancelled.") {} }  // null: hands-free was switched off, so you couldn't cancel
        }
        if (!started) return stop()
        var said = false
        say(if (accept) "Answering." else "Declining.") { all ->
            if (at == step && !said) { if (all) { said = true; after(CANCEL_WAIT, mine { act(accept, rang) }) } else stop() }
        }
        after(SPEECH_WAIT, mine { if (!said) stop() })  // still not said, so it isn't done
    }

    private fun act(accept: Boolean, rang: Boolean) {
        if (!ears.hears) return stop()  // "Molly cancel" couldn't have been heard
        ears.stopListeningFor()
        // Last, as declining would also end a call you had just answered yourself, so that needs a ringtone that is sounding now.
        if (!phone.answer || !still()) return stop()
        if (!phone.sounding && !accept) return unsure()
        if (!phone.sounding && rang) return stop()
        go(Phase.CHECKING)
        if (!(if (accept) phone.accept() else phone.decline())) return failed(accept)
        after(CHECK_WAIT, mine { if (phone.state == CallState.RINGING) failed(accept) else stop() })
    }

    /** The ringtone went quiet, so you may have answered. Says something only if the phone turns out to be ringing still. */
    private fun unsure() { go(Phase.CHECKING); after(CHECK_WAIT, mine { failed(false) }) }

    private fun failed(accept: Boolean) {
        stop()
        if (phone.state == CallState.RINGING) say("I couldn't ${if (accept) "answer" else "decline"} the call. Please use the phone's own buttons.") {}
    }

    private fun still() = phone.state == CallState.RINGING && !phone.quiet

    /** Notices a call that stopped ringing, or Pause, even if Android's message about it is late. */
    private fun watch(mine: Int): Unit = after(WATCH_EVERY) {
        if (mine == call && phase in WAITING) { if (still()) watch(mine) else stop() }
    }

    private fun go(next: Phase) { phase = next; step++ }

    /** Runs [work] only if nothing has moved on since. */
    private fun mine(work: () -> Unit): () -> Unit { val at = step; return { if (at == step) work() } }

    private fun close() {
        step++
        if (phase == Phase.ANNOUNCING || phase == Phase.TELLING) hush()
        if (phase == Phase.LISTENING || phase == Phase.TELLING) ears.stopListeningFor()
    }

    companion object {
        const val NUMBER_WAIT = 800L
        const val SPEECH_WAIT = 6_000L
        const val CANCEL_WAIT = 3_000L
        const val CHECK_WAIT = 3_000L
        const val WATCH_EVERY = 500L
        const val LISTEN_SECONDS = 30
        const val CANCEL_SECONDS = 10  // covers the speaking and the wait after it
        private val HIDDEN = setOf("-1", "-2")  // older ways of saying unknown and private
        private val WAITING = setOf(Phase.NAMING, Phase.ANNOUNCING, Phase.LISTENING, Phase.TELLING)
    }
}

/** [say] speaks and then tells whether all of it was spoken. [hush] stops that. These and [ears] are used from the main thread. */
class Calls(private val context: Context, private val store: Store, private val scope: CoroutineScope, private val ears: Ears,
            private val say: (String, (Boolean) -> Unit) -> Unit, private val hush: () -> Unit = {}) {
    // Off without the permission, so taking it away in Android's settings is enough.
    var announce: Boolean get() = on("call_announce") && granted(Manifest.permission.READ_PHONE_STATE)
        set(v) = store.setMeta("call_announce", if (v) "1" else "0")
    var answer: Boolean get() = on("call_answer") && granted(Manifest.permission.READ_PHONE_STATE) && granted(Manifest.permission.ANSWER_PHONE_CALLS)
        set(v) = store.setMeta("call_answer", if (v) "1" else "0")
    val listening get() = ears.on

    private val flow = CallFlow(RealPhone(), ears, say, hush, { ms, work -> scope.launch(Dispatchers.Main) { delay(ms); work() } })

    /** See [CallFlow.ringing]. */
    fun ringing(number: String?) = post { flow.ringing(number) }
    fun inCall() = post { flow.inCall() }
    fun ended() = post { flow.ended() }
    /** For Molly's Stop and Pause buttons. */
    fun stop() = post { flow.stop() }

    fun granted(permission: String) = context.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

    private fun on(key: String) = store.meta(key) == "1"
    private fun post(work: () -> Unit) { scope.launch(Dispatchers.Main) { work() } }

    @SuppressLint("MissingPermission")  // each use allows for a refusal
    @Suppress("DEPRECATION")  // the replacements for answering and for the state of every SIM are only for the default phone app
    private inner class RealPhone : Phone {
        private val telecom = context.getSystemService(TelecomManager::class.java)
        private val telephony = context.getSystemService(TelephonyManager::class.java)
        private val audio = context.getSystemService(AudioManager::class.java)
        private val notifications = context.getSystemService(NotificationManager::class.java)

        override val announce get() = this@Calls.announce
        override val answer get() = this@Calls.answer

        // With a second call waiting Android says "ringing", but the sound is still set up for the call in progress.
        override val state get() = when (attempt { telephony.callState }) {
            TelephonyManager.CALL_STATE_RINGING -> if (audio.mode == AudioManager.MODE_NORMAL || audio.mode == AudioManager.MODE_RINGTONE) CallState.RINGING else CallState.BUSY
            TelephonyManager.CALL_STATE_OFFHOOK -> CallState.BUSY
            else -> CallState.IDLE
        }

        override val quiet get() = on("stopped") || on("silent") || audio.getStreamVolume(AudioManager.STREAM_MUSIC) == 0 || audio.ringerMode != AudioManager.RINGER_MODE_NORMAL ||
            notifications.currentInterruptionFilter > NotificationManager.INTERRUPTION_FILTER_ALL

        override val sounding get() = audio.activePlaybackConfigurations.any { it.audioAttributes.usage == AudioAttributes.USAGE_NOTIFICATION_RINGTONE }

        override fun name(number: String, then: (String?) -> Unit) {
            scope.launch {  // off the main thread, as contacts can be slow
                val name = if (!granted(Manifest.permission.READ_CONTACTS)) null else attempt {
                    context.contentResolver.query(Uri.withAppendedPath(ContactsContract.PhoneLookup.CONTENT_FILTER_URI, Uri.encode(number)),
                        arrayOf(ContactsContract.PhoneLookup.DISPLAY_NAME), null, null, null)?.use { if (it.moveToFirst()) it.getString(0) else null }
                }
                post { then(name) }
            }
        }

        override fun emergency(number: String) = number.isNotBlank() && attempt { telephony.isEmergencyNumber(number) } == true

        override fun accept() = attempt { telecom.acceptRingingCall() } != null
        override fun decline() = state == CallState.RINGING && attempt { telecom.endCall() } == true

        /** Null if Android refused. The reason isn't logged, as it could hold the number. */
        private fun <T> attempt(work: () -> T): T? = try { work() } catch (_: RuntimeException) { null }
    }
}

/** Android's news about calls. It only arrives once you have allowed it in [CallSettings]. */
class CallReceiver : BroadcastReceiver() {
    @Suppress("DEPRECATION")  // the number's replacement is only for call screening apps
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != TelephonyManager.ACTION_PHONE_STATE_CHANGED) return
        val calls = (context.applicationContext as MollyApp).calls
        when (intent.getStringExtra(TelephonyManager.EXTRA_STATE)) {
            TelephonyManager.EXTRA_STATE_RINGING -> calls.ringing(
                if (intent.hasExtra(TelephonyManager.EXTRA_INCOMING_NUMBER)) intent.getStringExtra(TelephonyManager.EXTRA_INCOMING_NUMBER).orEmpty() else null)
            TelephonyManager.EXTRA_STATE_OFFHOOK -> calls.inCall()
            TelephonyManager.EXTRA_STATE_IDLE -> calls.ended()
        }
    }
}

private val ANNOUNCE_NEEDS = arrayOf(Manifest.permission.READ_PHONE_STATE, Manifest.permission.READ_CALL_LOG, Manifest.permission.READ_CONTACTS)
private val ANSWER_NEEDS = arrayOf(Manifest.permission.READ_PHONE_STATE, Manifest.permission.ANSWER_PHONE_CALLS)

@Composable
fun CallSettings(app: MollyApp) {
    val calls = app.calls
    var announce by remember { mutableStateOf(calls.announce) }
    var answer by remember { mutableStateOf(calls.answer) }
    var explaining by remember { mutableStateOf<String?>(null) }
    var problem by remember { mutableStateOf("") }

    fun settle(which: String) {
        if (which == "announce") {
            calls.announce = true
            announce = calls.announce
            if (!announce) { calls.announce = false; problem = "Saying who is calling stays off, because Molly isn't allowed to see when the phone rings." }
        } else {
            calls.answer = true
            answer = calls.answer
            if (!answer) { calls.answer = false; problem = "Answering by voice stays off, because Molly isn't allowed to answer and manage calls." }
        }
    }
    val askAnnounce = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { settle("announce") }
    val askAnswer = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { settle("answer") }

    Text("Incoming calls", style = MaterialTheme.typography.titleMedium)
    Toggle("Say who is calling", "Out loud, so people near you can hear the name", announce) {
        problem = ""
        if (it) explaining = "announce" else { calls.announce = false; announce = false }
    }
    if (announce) {
        val missing = listOfNotNull("the call log".takeIf { !calls.granted(Manifest.permission.READ_CALL_LOG) }, "contacts".takeIf { !calls.granted(Manifest.permission.READ_CONTACTS) })
        if (missing.isNotEmpty()) Quiet("Without ${missing.joinToString(" and ")} Molly can't look up names, so she says \"an unknown number\".")
    }
    Toggle("Answer or decline by voice", "Say \"Molly answer\" or \"Molly decline\" while the phone rings", answer) {
        problem = ""
        if (it) explaining = "answer" else { calls.answer = false; answer = false }
    }
    if (answer) Quiet((if (calls.listening) "" else "Hands-free listening is off, so this does nothing until you turn it on. ") +
        "Molly says what she will do and waits three seconds. Say \"Molly cancel\" or use the phone's own buttons to stop her.")
    if (problem.isNotEmpty()) {
        Text(problem, color = MaterialTheme.colorScheme.error)
        TextButton({
            app.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", app.packageName, null)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }) { Text("Open Molly's permissions") }
    }
    Quiet("Your usual phone app stays in charge. Molly does nothing when the phone is on silent, vibrate or Do Not Disturb, when Molly is silent or paused, when the media volume is at zero, or when you are already in a call. She keeps no record of who called.")

    explaining?.let { which ->
        AlertDialog({ explaining = null }, title = { Text(if (which == "announce") "Say who is calling?" else "Answer or decline by voice?") },
            text = {
                Text(if (which == "announce") "Android will ask about three things:\n\nPhone: to notice when it rings. Needed.\n\nCall log: Android gives the caller's number only to apps allowed to read this. Molly doesn't read your past calls.\n\n" +
                    "Contacts: to turn the number into a name.\n\nYou can refuse the last two. Molly then says \"an unknown number\". Molly sends nothing about your calls anywhere."
                else "Android will ask about phone calls, if it hasn't already. Molly needs it to notice when the phone rings and to answer or decline for you. She only does that after hearing \"Molly answer\" or \"Molly decline\".")
            },
            confirmButton = { TextButton({ explaining = null; if (which == "announce") askAnnounce.launch(ANNOUNCE_NEEDS) else askAnswer.launch(ANSWER_NEEDS) }) { Text("Continue") } },
            dismissButton = { TextButton({ explaining = null }) { Text("Cancel") } })
    }
}
