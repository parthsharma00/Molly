package app.molly

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp

/** The compact panel at the bottom of the screen. Opening it, with the side button or the mic, starts listening. */
class VoiceActivity : ComponentActivity() {
    private val app get() = application as MollyApp
    private val since = mutableStateOf(nowIso())
    private val askMic = registerForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        if (ok) app.voice.listen() else app.voice.state.value = Voice.State(problem = "Molly needs permission to use the microphone. You can allow it in Android's app settings, or type instead.")
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent { MollyTheme { Panel() } }
        if (savedInstanceState == null) begin()
    }

    override fun onNewIntent(intent: Intent) { super.onNewIntent(intent); begin() }

    /** Closing the panel closes the microphone. A reply being spoken goes on. */
    override fun onStop() { super.onStop(); if (isFinishing) app.voice.cancel() }

    private fun begin() {
        since.value = nowIso()
        if (app.control.paused.value) app.voice.state.value = Voice.State()
        else if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) app.voice.listen()
        else askMic.launch(Manifest.permission.RECORD_AUDIO)
    }

    @Composable
    private fun Panel() {
        val voice by app.voice.state.collectAsState()
        val writing by app.assistant.writing.collectAsState()
        val paused by app.control.paused.collectAsState()
        val version by app.store.version.collectAsState()
        val chat by app.assistant.conversation.collectAsState()
        val link by app.link.state.collectAsState()
        val messages = remember(version, chat, since.value) { app.store.messages(chat, 10).filter { it.text("created_at") >= since.value } }
        val job = remember(version, chat, since.value) { app.store.jobs().firstOrNull { it.text("created_at") >= since.value && it["status"] in OPEN_JOB } }
        val busy = voice.listening || voice.working || voice.speaking || writing != null || job?.get("status") == "running"

        Box(Modifier.fillMaxSize().clickable(remember { MutableInteractionSource() }, null, onClickLabel = "Close") { finish() }, Alignment.BottomCenter) {
            Surface(Modifier.widthIn(max = 520.dp).fillMaxWidth().clickable(remember { MutableInteractionSource() }, null) {},
                shape = RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp), color = MaterialTheme.colorScheme.surface, tonalElevation = 2.dp, shadowElevation = 12.dp) {
                Column(Modifier.navigationBarsPadding().imePadding().padding(20.dp, 16.dp, 20.dp, 12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(when {
                            paused -> "Molly is paused"
                            voice.listening -> "Listening"
                            voice.working -> "Working out what you said"
                            writing != null -> "Thinking on this phone"
                            job != null -> jobText(job, link)
                            voice.speaking -> "Speaking"
                            else -> "Molly"
                        }, Modifier.weight(1f).semantics { liveRegion = LiveRegionMode.Polite }, style = MaterialTheme.typography.titleMedium)
                        IconButton({ startActivity(Intent(this@VoiceActivity, MainActivity::class.java)); finish() }) { Icon(Icons.Chat, "Open Molly") }
                        IconButton({ finish() }) { Icon(Icons.Close, "Close") }
                    }
                    Presence(mood(paused, voice, writing != null || job != null), Modifier.fillMaxWidth().height(72.dp), voice.level)
                    val heard = voice.heard.ifEmpty { messages.lastOrNull { it["role"] == "user" }?.text("text").orEmpty() }
                    if (heard.isNotEmpty()) Text(heard, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    val answer = writing ?: messages.lastOrNull()?.takeIf { it["role"] == "assistant" }?.text("text").orEmpty()
                    if (answer.isNotEmpty()) Text(answer.replace("**", ""), Modifier.heightIn(max = 300.dp).verticalScroll(rememberScrollState()))
                    if (voice.problem.isNotEmpty()) Text(voice.problem, color = MaterialTheme.colorScheme.error)
                    var typed by remember { mutableStateOf("") }
                    val send = { if (app.assistant.submit(typed, "typed")) typed = "" }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        if (paused) Button({ app.assistant.resume() }, Modifier.weight(1f)) { Text("Resume") }
                        else {
                            Composer(typed, { typed = it; if (voice.listening || voice.problem.isNotEmpty()) app.voice.cancel() }, "Or type", send, Modifier.weight(1f))
                            when {
                                voice.listening -> FilledIconButton({ app.voice.done() }, Modifier.size(52.dp)) { Icon(Icons.Tasks, "Done speaking") }
                                typed.isNotBlank() -> FilledIconButton(send, Modifier.size(52.dp)) { Icon(Icons.Send, "Send") }
                                !busy -> FilledIconButton({ begin() }, Modifier.size(52.dp)) { Icon(Icons.Mic, "Speak") }
                            }
                            if (busy) FilledIconButton({ app.assistant.interrupt(); job?.let(app.assistant::cancelJob) }, Modifier.size(52.dp),
                                colors = IconButtonDefaults.filledIconButtonColors(MaterialTheme.colorScheme.error, MaterialTheme.colorScheme.onError)) { Icon(Icons.Stop, "Stop") }
                        }
                    }
                }
            }
        }
    }
}
