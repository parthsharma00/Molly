package app.molly

import android.content.Context
import android.content.Intent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.security.MessageDigest

/** A newer version of this app that Windows has. */
data class NewApp(val code: Long, val version: String, val size: Long, val sha256: String) {
    companion object {
        fun from(about: JSONObject?, installed: Long): NewApp? {
            if (about == null) return null
            val app = NewApp(about.optLong("code"), about.optString("version"), about.optLong("size"), about.optString("sha256"))
            return app.takeIf { it.code > installed && it.size > 0 && it.sha256.length == 64 }
        }
    }
}

/**
 * Fetches a new version of this app from the paired computer and opens Android's installer. Android asks before
 * installing, and refuses anything not signed with the same key as the app already here.
 */
class AppUpdate(private val context: Context, private val link: Link, private val scope: CoroutineScope) {
    data class State(val busy: Boolean = false, val part: Float = 0f, val problem: String = "")
    val state = MutableStateFlow(State())

    fun start(app: NewApp) {
        if (state.value.busy) return
        state.value = State(busy = true)
        scope.launch {
            val folder = File(context.cacheDir, "updates")
            try {
                val file = File(folder, "molly-${app.code}.apk")
                if (!(file.exists() && digest(file) == app.sha256)) {
                    folder.deleteRecursively()
                    folder.mkdirs()
                    link.fetchApp(app, file) { state.value = State(busy = true, part = it) }
                    if (digest(file) != app.sha256) { file.delete(); throw IOException("The download was damaged. Try again.") }
                }
                val uri = FileProvider.getUriForFile(context, "${context.packageName}.files", file)
                context.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK))
                state.value = State()
            } catch (e: LinkRefused) {
                state.value = State(problem = e.message ?: "Windows refused the request.")
            } catch (e: IOException) {
                state.value = State(problem = "The update couldn't be fetched. Keep Molly open on both devices, then try again.")
            }
        }
    }

    private fun digest(file: File): String {
        val sha = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(1 shl 16)
            while (true) { val n = input.read(buffer); if (n < 0) break; sha.update(buffer, 0, n) }
        }
        return sha.digest().joinToString("") { "%02x".format(it) }
    }
}

@Composable
fun UpdateBanner(app: MollyApp, link: LinkState) {
    val state by app.update.state.collectAsState()
    var later by remember { mutableStateOf(false) }
    AnimatedVisibility(link.newApp != null && !later) {
        val new = link.newApp ?: return@AnimatedVisibility
        Surface(color = MaterialTheme.colorScheme.primaryContainer) {
            Column(Modifier.fillMaxWidth().padding(16.dp, 8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(when {
                        state.busy -> "Fetching the new version from ${link.name}"
                        state.problem.isNotEmpty() -> state.problem
                        else -> "A newer Molly is ready"
                    }, Modifier.weight(1f))
                    if (!state.busy) {
                        TextButton({ later = true }) { Text("Later") }
                        Button({ app.update.start(new) }) { Text("Update") }
                    }
                }
                if (state.busy) LinearProgressIndicator({ state.part }, Modifier.fillMaxWidth().padding(vertical = 8.dp))
            }
        }
    }
}
