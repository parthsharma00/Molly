package app.molly

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay

@Composable
fun HandsFreeSettings(app: MollyApp) {
    val hands = app.handsFree
    val state by hands.state.collectAsState()
    var on by remember { mutableStateOf(hands.enabled) }
    var problem by remember { mutableStateOf("") }
    var locked by remember { mutableStateOf(hands.locked) }
    var mic by remember { mutableStateOf(app.mics.chosen) }
    var mics by remember { mutableStateOf(app.mics.all()) }
    LaunchedEffect(state.step) {  // headsets come and go, and the notification can switch it off
        while (true) { on = hands.enabled; mics = app.mics.all(); delay(2000) }
    }
    fun start() { problem = hands.turnOn().orEmpty(); on = hands.enabled }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok -> if (ok) start() else problem = "Molly needs permission to use the microphone." }

    Heading("Hands-free")
    Toggle("Listen for Hey Molly", "Keeps the microphone on, with a notification all the while. Uses more battery", on) { want ->
        if (!want) { hands.turnOff(); on = false; problem = "" }
        else if (app.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) start()
        else ask.launch(Manifest.permission.RECORD_AUDIO)
    }
    Quiet("The sound is checked on this phone for that phrase only. Nothing is recorded or sent. A TV or a similar phrase can wake her by mistake.")
    if (problem.isNotEmpty()) Text(problem, color = MaterialTheme.colorScheme.error)
    if (on) {
        Text(when (state.step) {
            HandsFree.Step.LISTENING -> "Listening with: ${state.mic}"
            HandsFree.Step.ACTIVE -> "Heard you"
            HandsFree.Step.OFF -> "Starting"
            else -> "Not listening right now"
        })
        LinearProgressIndicator({ state.level }, Modifier.fillMaxWidth().padding(vertical = 4.dp))
        if (state.note.isNotEmpty()) Quiet(state.note)
        Quiet(remember(state.step, state.mic) { hands.summary() })
        Toggle("Also while the phone is locked", "Anyone near the phone could then ask her things and hear the answers", locked) { locked = it; hands.locked = it }
    }
    Text("Microphone for hands-free")
    Choices(listOf("auto" to "Headset when connected, otherwise this phone") + mics.map { it.key to it.name }, mic) { mic = it; app.mics.chosen = it }
    Quiet("Android uses one microphone at a time. A Bluetooth headset's microphone turns its music off or down to call quality, so the first choice uses this phone while music plays.")
}
