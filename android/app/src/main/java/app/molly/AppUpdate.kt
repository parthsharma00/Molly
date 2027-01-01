package app.molly

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.provider.Settings
import android.util.Log
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import androidx.core.content.IntentCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.security.MessageDigest

/** A newer version of this app that Windows has. */
data class NewApp(val code: Long, val version: String, val size: Long, val sha256: String) {
    companion object {
        fun from(about: JSONObject?, installed: Long): NewApp? {
            if (about == null) return null
            val app = NewApp(about.optLong("code"), about.optString("version"), about.optLong("size"), about.optString("sha256"))
            return app.takeIf { it.code > installed && it.size > 0 && it.sha256.matches(Regex("[0-9a-f]{64}")) }
        }
    }
}

enum class Step { IDLE, ALLOW, FETCHING, CHECKING, INSTALLING, CONFIRM, FAILED }

/**
 * Updates this app from the paired computer. It only ever starts from the user's tap on Update: fetch, check, then
 * hand it to Android (see [Installer]). If Android wants to ask as well, its own window opens and the banner says so.
 */
class AppUpdate(private val context: Context, private val store: Store, private val scope: CoroutineScope, private val installer: Installer,
                private val fetch: suspend (NewApp, File, (Float) -> Unit) -> Unit) {
    data class State(val step: Step = Step.IDLE, val part: Float = 0f, val text: String = "")
    val state = MutableStateFlow(State())
    val folder = File(context.cacheDir, "updates")
    private var job: Job? = null
    private var window: Intent? = null  // what Android wants shown to the user
    private val lock = Mutex()  // so that an answer waits until its session is written down

    // Kept in the database, because Android may close Molly while its own window is open.
    private var session: Int get() = store.meta("update_session")?.toIntOrNull() ?: -1; set(id) = store.setMeta("update_session", "$id")

    fun start(app: NewApp) {
        if (state.value.step in BUSY) return
        if (!installer.allowed()) {
            state.value = State(Step.ALLOW, text = "Android needs your permission once. Open settings, turn on Allow from this source for Molly, then come back and press Update.")
            return
        }
        val before = job
        state.value = State(Step.FETCHING)
        job = scope.launch {
            try {
                before?.join()  // it may still be tidying up after a cancel
                endSession()
                val file = fetched(app)
                store.setMeta("update_code", "${app.code}")
                advance(Step.CHECKING, Step.INSTALLING)
                try {
                    lock.withLock { session = installer.commit(file) }
                } catch (e: IOException) {
                    Log.w("Molly", "No install session", e)
                    return@launch systemInstaller(file, "Molly couldn't install this by herself.")
                }
                delay(ANSWER_MS)
                if (state.value.step == Step.INSTALLING) fail("Android hasn't said whether the update worked. Close Molly and open her again, then check whether Update is still offered.")
            } catch (e: LinkRefused) {
                if (e.code == 410) folder.deleteRecursively()  // the laptop has a different build now
                fail(e.message ?: "Windows refused the request.")
            } catch (e: Problem) {
                fail(e.message!!)
            } catch (e: IOException) {
                Log.i("Molly", "Update stopped: $e")
                fail("The connection to your laptop was lost. Keep Molly open on both devices, then press Update to carry on from here.")
            }
        }
    }

    private class Problem(text: String) : IOException(text)

    /** The next step, unless Cancel came first. */
    private suspend fun advance(from: Step, to: Step) {
        state.update { if (it.step == from) State(to) else it }
        currentCoroutineContext().ensureActive()
    }
    private fun fail(text: String) { state.value = State(Step.FAILED, text = text) }

    /** The new version, whole and checked. A download that was cut off carries on where it stopped. */
    private suspend fun fetched(app: NewApp): File {
        val name = "molly-${app.code}-${app.sha256.take(12)}"
        val file = File(folder, "$name.apk")
        val part = File(folder, "$name.part")
        folder.mkdirs()
        folder.listFiles()?.filter { it != file && it != part }?.forEach { it.deleteRecursively() }
        if (!file.exists()) {
            // The download, Android's copy of it, and the installed app all need room for a moment.
            if (folder.usableSpace < app.size * 3 - part.length()) throw Problem("There isn't enough free space for the update. Free about ${app.size * 3 / 1_000_000} MB, then try again.")
            fetch(app, part) { done -> state.update { if (it.step == Step.FETCHING) it.copy(part = done) else it } }
        }
        advance(Step.FETCHING, Step.CHECKING)
        val got = if (file.exists()) file else part
        if (got.length() != app.size || sha256(got) != app.sha256) {
            got.delete()
            throw Problem("The download was damaged, so it was deleted. Press Update to fetch it again.")
        }
        installer.check(got, app)?.let { got.delete(); throw Problem(it) }
        if (got == part && !part.renameTo(file)) throw Problem("The update couldn't be saved on this phone. Try again.")
        return file
    }

    /** What Android says about the session, sooner or later. */
    fun onStatus(intent: Intent): Job = scope.launch {
        lock.withLock {
            if (intent.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, -2) != session) return@launch
            val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
            Log.i("Molly", "Install status $status: ${intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)}")
            job?.cancel()
            if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                window = IntentCompat.getParcelableExtra(intent, Intent.EXTRA_INTENT, Intent::class.java)
                return@launch ask(explain(status))
            }
            session = -1
            val file = folder.listFiles()?.singleOrNull { it.extension == "apk" }
            when {
                status == PackageInstaller.STATUS_SUCCESS -> state.value = State()
                useSystemInstaller(status) && file != null -> systemInstaller(file, explain(status))
                else -> {
                    if (status == PackageInstaller.STATUS_FAILURE_INVALID || status == PackageInstaller.STATUS_FAILURE_CONFLICT) folder.deleteRecursively()
                    fail(explain(status))
                }
            }
        }
    }

    private fun systemInstaller(file: File, why: String) {
        window = Intent(Intent.ACTION_VIEW).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            .setDataAndType(FileProvider.getUriForFile(context, "${context.packageName}.files", file), "application/vnd.android.package-archive")
        ask("$why Android's installer can try: tap Update in its window. If Samsung's Auto Blocker stops it, whether to change that setting is up to you.")
    }

    private fun ask(text: String) {
        state.value = State(Step.CONFIRM, text = text)
        // Android only lets an app that is on screen open a window.
        if ((context.applicationContext as MollyApp).onScreen) showConfirmation() else tell("Android needs your OK", "Open Molly to finish updating her.")
    }

    fun showConfirmation() {
        try {
            context.startActivity(Intent(window ?: return fail("Press Update to try again.")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        } catch (e: ActivityNotFoundException) {
            fail("This phone has no installer Molly can open. Nothing changed.")
        } catch (e: SecurityException) {
            fail("This phone didn't let Molly open its installer. Nothing changed.")
        }
    }

    fun openSettings() {
        context.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    /** Gives up and removes what was fetched. Once Android is installing, only Android can stop it. */
    fun cancel() {
        if (state.value.step == Step.INSTALLING) return
        val running = job
        running?.cancel()
        state.value = State()
        job = scope.launch { running?.join(); endSession(); folder.deleteRecursively() }
    }

    private suspend fun endSession() = lock.withLock {
        val id = session
        session = -1  // first, so that its "cancelled" isn't reported as news
        window = null
        if (id >= 0) installer.abandon(id)
    }

    /** Android has just put a new version in place, which closes Molly. */
    fun replaced() {
        val code = context.packageManager.getPackageInfo(context.packageName, 0).longVersionCode
        if (store.meta("update_code") != "$code") return
        store.removeMeta("update_code")
        session = -1
        folder.deleteRecursively()
        store.log("control", "Updated Molly on this phone to build $code")
        tell("Molly is updated", "Tap to open her.")
    }

    private fun tell(title: String, text: String) = (context.applicationContext as MollyApp).reminders.news(title, text)

    private companion object {
        const val ANSWER_MS = 180_000L
        val BUSY = setOf(Step.FETCHING, Step.CHECKING, Step.INSTALLING)
    }
}

/**
 * Adds to [to] until it holds [size] bytes. [piece] returns the bytes from an offset. A piece that doesn't arrive is
 * asked for again, 4 times in all. What did arrive is kept, so the next call carries on from there.
 */
suspend fun fetchPieces(size: Long, to: File, piece: suspend (offset: Long) -> ByteArray, pauseMs: Long = 1000, progress: (Float) -> Unit) {
    if (to.length() > size) to.delete()
    FileOutputStream(to, true).use { out ->
        var done = to.length()
        progress(done.toFloat() / size)
        while (done < size) {
            var tries = 0
            var bytes: ByteArray? = null
            while (bytes == null) try {
                bytes = piece(done)
            } catch (e: LinkRefused) { throw e } catch (e: IOException) {
                if (++tries == 4) throw e
                delay(pauseMs * tries)
            }
            currentCoroutineContext().ensureActive()
            if (bytes.isEmpty() || done + bytes.size > size) throw IOException("The laptop sent the wrong amount")
            out.write(bytes)
            done += bytes.size
            progress(done.toFloat() / size)
        }
    }
}

fun sha256(file: File): String {
    val sha = MessageDigest.getInstance("SHA-256")
    file.inputStream().use { input ->
        val buffer = ByteArray(1 shl 16)
        while (true) { val n = input.read(buffer); if (n < 0) break; sha.update(buffer, 0, n) }
    }
    return sha.digest().joinToString("") { "%02x".format(it) }
}

@Composable
fun UpdateBanner(app: MollyApp, link: LinkState) {
    val update = app.update
    val state by update.state.collectAsState()
    var later by remember { mutableStateOf(false) }
    val busy = state.step == Step.FETCHING || state.step == Step.CHECKING || state.step == Step.INSTALLING
    if (busy) {  // a dark screen would soon cut the connection
        val view = LocalView.current
        DisposableEffect(view) { view.keepScreenOn = true; onDispose { view.keepScreenOn = false } }
    }
    AnimatedVisibility(state.step != Step.IDLE || (link.newApp != null && !later)) {
        Surface(color = MaterialTheme.colorScheme.primaryContainer) {
            Column(Modifier.fillMaxWidth().padding(16.dp, 8.dp)) {
                Text(when (state.step) {
                    Step.IDLE -> "A newer Molly is ready on ${link.name}"
                    Step.FETCHING -> "Fetching the new version from ${link.name}: ${(state.part * 100).toInt()}%"
                    Step.CHECKING -> "Checking the new version"
                    Step.INSTALLING -> "Installing. Molly will close, and a notification will say when she's ready."
                    else -> state.text
                })
                if (state.step == Step.FETCHING) LinearProgressIndicator({ state.part }, Modifier.fillMaxWidth().padding(vertical = 8.dp))
                else if (busy) LinearProgressIndicator(Modifier.fillMaxWidth().padding(vertical = 8.dp))
                Row(Modifier.fillMaxWidth(), Arrangement.End, Alignment.CenterVertically) {
                    when (state.step) {
                        Step.IDLE -> TextButton({ later = true }) { Text("Later") }
                        Step.INSTALLING -> Unit
                        Step.FAILED -> TextButton({ update.state.value = AppUpdate.State(); later = true }) { Text("Later") }
                        else -> TextButton({ update.cancel() }) { Text("Cancel") }
                    }
                    if (state.step == Step.ALLOW) TextButton({ update.openSettings() }) { Text("Open settings") }
                    if (state.step == Step.CONFIRM) Button({ update.showConfirmation() }) { Text("Show it again") }
                    if (!busy && state.step != Step.CONFIRM) link.newApp?.let { new -> Button({ update.start(new) }) { Text("Update") } }
                }
            }
        }
    }
}
