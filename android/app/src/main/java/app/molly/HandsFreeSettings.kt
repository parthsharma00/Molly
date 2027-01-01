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
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
fun HandsFreeSettings(app: MollyApp) {
    val hands = app.handsFree
    val scope = rememberCoroutineScope()
    val state by hands.state.collectAsState()
    var on by remember { mutableStateOf(hands.enabled) }
    var problem by remember { mutableStateOf("") }
    var locked by remember { mutableStateOf(hands.locked) }
    var mic by remember { mutableStateOf(app.mics.chosen) }
    var mics by remember { mutableStateOf(app.mics.all()) }
    var starting by remember { mutableStateOf<Job?>(null) }
    var testing by remember { mutableStateOf<Job?>(null) }
    var tested by remember { mutableStateOf(HandsFree.State()) }
    LaunchedEffect(state.step) {  // headsets come and go, and the notification can switch it off
        while (true) { if (starting?.isActive != true) on = hands.enabled; mics = app.mics.all(); delay(2000) }
    }
    fun start() { on = true; problem = ""; testing?.cancel(); starting = scope.launch { problem = hands.turnOn().orEmpty(); on = hands.enabled } }
    fun test() { problem = ""; testing = scope.launch { try { hands.test { tested = it } } finally { if (tested.step != HandsFree.Step.PROBLEM) tested = HandsFree.State() } } }
    var then by remember { mutableStateOf({}) }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok -> if (ok) then() else problem = HandsFree.NO_PERMISSION }
    fun allowed(work: () -> Unit) {
        if (app.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) work()
        else { then = work; ask.launch(Manifest.permission.RECORD_AUDIO) }
    }

    Heading("Hands-free")
    Toggle("Listen for Hey Molly", "Keeps the microphone on, with a notification all the while. Uses more battery", on) { want ->
        if (want) allowed(::start) else { starting?.cancel(); hands.turnOff(); on = false; problem = "" }
    }
    Quiet("The sound is checked on this phone for that phrase only. Nothing is recorded or sent. A TV or a similar phrase can wake her by mistake.")
    if (problem.isNotEmpty()) Text(problem, color = MaterialTheme.colorScheme.error)
    if (on) {
        Meter(when (state.step) {
            HandsFree.Step.LISTENING -> "Listening with: ${state.mic}"
            HandsFree.Step.ACTIVE -> "Busy with your request"
            HandsFree.Step.OFF -> "Starting"
            else -> "Can't hear right now"
        }, state)
        Quiet(remember(state.step, state.mic) { hands.summary() })
        Toggle("Also while the phone is locked", "Anyone near the phone could then ask her things and hear the answers", locked) { locked = it; hands.locked = it }
    }
    Text("Microphone for hands-free")
    Choices(listOf("auto" to "Headset when connected, otherwise this phone") + mics.map { it.key to it.name }, mic) { mic = it; app.mics.chosen = it }
    Quiet("Android uses one microphone at a time. A Bluetooth headset's microphone stops its music or makes it sound like a phone call, so the first choice uses another microphone while music plays. " +
        "This is for hearing \"Hey Molly\". Your request after it is heard by the phone's own speech service, which picks its microphone itself.")
    if (!on) {
        val busy = testing?.isActive == true && tested.step == HandsFree.Step.LISTENING
        if (busy) Meter("Testing: ${tested.mic}", tested) else if (tested.step == HandsFree.Step.PROBLEM) Text(tested.note, color = MaterialTheme.colorScheme.error)
        OutlinedButton({ if (busy) testing?.cancel() else allowed { if (testing?.isActive != true) test() } }) { Text(if (busy) "Stop the test" else "Test the microphone for ten seconds") }
    }
}

@Composable
private fun Meter(title: String, state: HandsFree.State) {
    Text(title)
    LinearProgressIndicator({ state.level }, Modifier.fillMaxWidth().padding(vertical = 4.dp))
    if (state.note.isNotEmpty()) Quiet(state.note)
}
