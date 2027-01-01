package app.molly

import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

@Composable
fun SettingsScreen(app: MollyApp, say: (String) -> Unit, onPair: (Pairing) -> Unit) {
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp, 8.dp, 16.dp, 32.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        WindowsSettings(app, onPair)
        HorizontalDivider()
        VoiceSettings(app)
        HorizontalDivider()
        HandsFreeSettings(app)
        HorizontalDivider()
        CallSettings(app)
        HorizontalDivider()
        MediaSettings(app)
        HorizontalDivider()
        ModelSettings(app, say)
        HorizontalDivider()
        Heading("Privacy")
        Quiet("Everything stays on this phone and on the Windows computer you pair. Molly uses no paid services and has no accounts.")
    }
}

@Composable
fun Heading(text: String) = Text(text, style = MaterialTheme.typography.titleMedium)

@Composable
private fun WindowsSettings(app: MollyApp, onPair: (Pairing) -> Unit) {
    val link by app.link.state.collectAsState()
    val version by app.store.version.collectAsState()
    val unsent = remember(version, link) { app.store.unsent() }
    var code by remember { mutableStateOf("") }
    var bad by remember { mutableStateOf(false) }
    var asking by remember { mutableStateOf(false) }
    Heading("Windows")
    if (link.paired) {
        Text("${link.name}: ${if (link.online) "connected" else "unavailable"}")
        Quiet((link.lastSync?.let { "Last synced ${friendly(it)}. " } ?: "Not synced yet. ") +
            if (unsent > 0) "$unsent ${if (unsent == 1) "change is" else "changes are"} waiting to be sent." else "Everything here has been sent.")
        if (link.online && link.model.isNotEmpty()) Quiet("Model on Windows: ${link.model}")
        Row {
            OutlinedButton({ app.scope.launch { app.link.sync() } }) { Text("Sync now") }
            Spacer(Modifier.width(8.dp))
            TextButton({ asking = true }) { Text("Disconnect") }
        }
    } else {
        Quiet("On Windows, open Molly's Phone page and turn on phone sync. Scan the code with this phone's camera, or paste its link here.")
        OutlinedTextField(code, { code = it; bad = false }, Modifier.fillMaxWidth(), label = { Text("Pairing link") }, singleLine = true,
            isError = bad, supportingText = if (bad) ({ Text("That isn't a pairing link. It starts with molly://pair") }) else null)
        Button({ Pairing.parse(code)?.let { onPair(it); code = "" } ?: run { bad = true } }, enabled = code.isNotBlank()) { Text("Connect") }
    }
    Text("Questions that need a language model")
    var where by remember { mutableStateOf(app.assistant.questions) }
    Choices(listOf("auto" to "Windows when it's available, otherwise this phone", "phone" to "Always this phone", "windows" to "Always Windows, waiting if needed"), where) { where = it; app.assistant.questions = it }
    if (asking) AlertDialog({ asking = false }, title = { Text("Disconnect from Windows?") },
        text = { Text("Both devices keep what they have, but stop sharing changes. To connect again you'll need a new code.") },
        confirmButton = { TextButton({ asking = false; app.link.unpair() }) { Text("Disconnect") } },
        dismissButton = { TextButton({ asking = false }) { Text("Cancel") } })
}

@Composable
private fun VoiceSettings(app: MollyApp) {
    val context = app.applicationContext
    var silent by remember { mutableStateOf(app.voice.silent) }
    var speak by remember { mutableStateOf(app.voice.speak) }
    var online by remember { mutableStateOf(app.voice.online) }
    Heading("Voice")
    Toggle("Silent", "Never speak replies", silent) { silent = it; app.voice.silent = it }
    if (!silent) Choices(listOf("voice" to "Speak replies when I speak", "always" to "Speak every reply", "never" to "Don't speak replies"), speak) { speak = it; app.voice.speak = it }
    Quiet(if (app.voice.offlineAvailable) "Speech is recognised on this phone, after you press the mic or the assistant button. The microphone is off otherwise, unless you turn on hands-free below."
        else "This phone reports no offline speech recognition.")
    if (!app.voice.offlineAvailable) Toggle("Allow the phone's online speech service", "What you say would be sent to its provider, usually Google or Samsung", online) { online = it; app.voice.online = it }
    OutlinedButton({
        context.startActivity(Intent(Settings.ACTION_VOICE_INPUT_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }) { Text("Choose the digital assistant app") }
    Quiet("Pick Molly as the digital assistant. On a Samsung phone, then set Settings, Advanced features, Side button, Long press to Digital assistant.")
}

@Composable
private fun ModelSettings(app: MollyApp, say: (String) -> Unit) {
    val changed by app.llm.changed.collectAsState()
    val download by app.llm.download.collectAsState()
    var confirm by remember { mutableStateOf<Model?>(null) }
    var test by remember { mutableStateOf<Job?>(null) }
    var result by remember { mutableStateOf(app.store.meta("speed_test").orEmpty()) }
    val scope = rememberCoroutineScope()
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri != null) scope.launch {
            val name = app.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { if (it.moveToFirst()) it.getString(0) else null } ?: "Your model"
            if (!name.endsWith(".litertlm")) return@launch say("Choose a file ending in .litertlm")
            say("Copying $name")
            try { app.llm.importFile(uri, name); say("$name is ready") } catch (e: java.io.IOException) { say("Couldn't copy the file: ${e.message}") }
        }
    }
    Heading("Language model on this phone")
    Quiet("Optional. Commands, tasks, reminders and search work without one. The main model answers first. If there isn't enough free memory for it, the light one does.")
    if (test != null) Row(verticalAlignment = Alignment.CenterVertically) { LinearProgressIndicator(Modifier.weight(1f)); TextButton({ test?.cancel(); test = null }) { Text("Stop test") } }
    if (result.isNotEmpty()) SelectionContainer { Text(result, style = MaterialTheme.typography.bodySmall) }
    key(changed) {
        for (model in app.llm.models) OutlinedCard(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(model.name, style = MaterialTheme.typography.titleSmall)
                Quiet("${model.note}. ${model.megabytes} MB")
                val current = download?.takeIf { it.id == model.id }
                if (app.llm.installed(model)) {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        FilterChip(app.llm.main == model.id, { app.llm.main = model.id }, { Text("Main") })
                        FilterChip(app.llm.light == model.id, { app.llm.light = model.id }, { Text("Light") })
                        TextButton({
                            test = scope.launch {
                                result = "Testing ${model.name}…"
                                result = try { app.llm.measure(model) } catch (e: CancellationException) { result = ""; throw e } catch (e: Exception) { "${model.name} could not run: ${e.message}" }
                                test = null
                            }
                        }, enabled = test == null) { Text("Test speed") }
                        TextButton({ scope.launch { app.llm.remove(model) } }, enabled = test == null) { Text("Remove") }
                    }
                } else if (current != null && current.problem.isEmpty()) {
                    val part = current.done.toFloat() / current.total.coerceAtLeast(1)
                    LinearProgressIndicator({ part }, Modifier.fillMaxWidth())
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Quiet(if (part >= 1f) "Checking the file" else "${current.done / 1_000_000} of ${current.total / 1_000_000} MB. Keep Molly open")
                        TextButton({ app.llm.cancelDownload() }) { Text("Stop") }
                    }
                } else {
                    if (current != null) Text(current.problem, color = MaterialTheme.colorScheme.error)
                    OutlinedButton({ confirm = model }, enabled = download == null || download!!.problem.isNotEmpty()) { Text("Download") }
                }
            }
        }
        var gpu by remember { mutableStateOf(app.llm.gpu) }
        Toggle("Use the graphics chip", "May be faster or may not work on this phone. Molly falls back to the processor", gpu) { gpu = it; app.llm.gpu = it }
    }
    TextButton({ pick.launch(arrayOf("*/*")) }) { Text("Use a model file from this phone") }
    confirm?.let { m ->
        AlertDialog({ confirm = null }, title = { Text("Download ${m.name}?") },
            text = { Text("${m.megabytes} MB from huggingface.co (litert-community). It's free, with an Apache 2.0 licence. Wi-Fi is best, and Molly needs to stay open.") },
            confirmButton = { TextButton({ confirm = null; app.llm.startDownload(m) }) { Text("Download") } },
            dismissButton = { TextButton({ confirm = null }) { Text("Cancel") } })
    }
}

@Composable
fun Choices(options: List<Pair<String, String>>, chosen: String, choose: (String) -> Unit) = Column {
    for ((id, label) in options) Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).selectable(chosen == id, role = Role.RadioButton) { choose(id) }, verticalAlignment = Alignment.CenterVertically) {
        RadioButton(chosen == id, null)
        Text(label, Modifier.padding(start = 12.dp))
    }
}

@Composable
fun Toggle(label: String, about: String, on: Boolean, set: (Boolean) -> Unit) =
    Row(Modifier.fillMaxWidth().toggleable(on, role = Role.Switch, onValueChange = set), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) { Text(label); Quiet(about) }
        Spacer(Modifier.width(12.dp))
        Switch(on, null)
    }
