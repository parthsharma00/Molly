package app.molly

import android.Manifest
import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.*
import androidx.compose.animation.core.tween
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    private val app get() = application as MollyApp
    private val askNotifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}
    private val pairing = mutableStateOf<Pairing?>(null)
    private val badLink = mutableStateOf(false)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        if (savedInstanceState == null) {
            readLink(intent)
            if (Build.VERSION.SDK_INT >= 33) askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        setContent { MollyTheme { Main() } }
    }

    override fun onNewIntent(intent: Intent) { super.onNewIntent(intent); readLink(intent) }

    private fun readLink(intent: Intent) {
        val link = intent.data ?: return
        pairing.value = Pairing.parse(link.toString())
        badLink.value = pairing.value == null
    }

    @OptIn(ExperimentalMaterial3Api::class)
    @Composable
    private fun Main() {
        var page by rememberSaveable { mutableStateOf("Chat") }
        var side by rememberSaveable { mutableStateOf("") }  // Settings or Guide, over the pages
        var draft by rememberSaveable { mutableStateOf("") }
        val paused by app.control.paused.collectAsState()
        val link by app.link.state.collectAsState()
        val snack = remember { SnackbarHostState() }
        val scope = rememberCoroutineScope()
        val say: (String) -> Unit = { scope.launch { snack.showSnackbar(it) } }
        BackHandler(side.isNotEmpty() || page != "Chat") { if (side.isNotEmpty()) side = "" else page = "Chat" }
        val choose: (String) -> Unit = { draft = it; page = "Chat"; side = "" }
        val voice by app.voice.state.collectAsState()
        val writing by app.assistant.writing.collectAsState()
        val mood = mood(paused, voice, writing != null)

        Scaffold(
            topBar = {
                TopAppBar(
                    navigationIcon = { if (side.isNotEmpty()) IconButton({ side = "" }) { Icon(Icons.Back, "Back") } },
                    title = {
                        Column {
                            Text(side.ifEmpty { page }, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                            Text(linkText(link), style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    },
                    actions = {
                        TextButton({ if (paused) app.assistant.resume() else app.assistant.pause() }) {
                            Icon(if (paused) Icons.Play else Icons.Pause, null, Modifier.size(20.dp))
                            Spacer(Modifier.width(6.dp))
                            Text(if (paused) "Resume" else "Pause")
                        }
                        if (side != "Guide") IconButton({ side = "Guide" }) { Icon(Icons.Help, "Guide") }
                        if (side != "Settings") IconButton({ side = "Settings" }) { Icon(Icons.Settings, "Settings") }
                    })
            },
            bottomBar = {
                if (side.isEmpty()) NavigationBar {
                    for ((name, icon) in PAGES)
                        NavigationBarItem(page == name, { page = name }, { Icon(icon, null) }, label = { Text(name) })
                }
            },
            snackbarHost = { SnackbarHost(snack) },
        ) { padding ->
            Column(Modifier.padding(padding).consumeWindowInsets(padding).imePadding().fillMaxSize()) {
                if (paused) Surface(color = MaterialTheme.colorScheme.errorContainer) {
                    Text("Molly is paused. Requests and reminders wait until you press Resume.", Modifier.fillMaxWidth().padding(16.dp, 10.dp),
                        color = MaterialTheme.colorScheme.onErrorContainer)
                }
                UpdateBanner(app, link)
                // While Molly thinks or speaks, the ribbon shows it on every page. The voice panel has its own.
                AnimatedVisibility(writing != null || voice.speaking) { Presence(mood, Modifier.fillMaxWidth().height(36.dp).padding(horizontal = 16.dp), voice.level) }
                AnimatedContent(side.ifEmpty { page }, Modifier.weight(1f), label = "page", transitionSpec = {
                    val order = PAGES.map { it.first } + listOf("Guide", "Settings")
                    val way = if (order.indexOf(targetState) > order.indexOf(initialState)) 1 else -1
                    (fadeIn(tween(200, 60)) + slideInHorizontally(tween(260)) { it / 12 * way }) togetherWith fadeOut(tween(90))
                }) { shown -> when (shown) {
                    "Settings" -> SettingsScreen(app, say, onPair = { pairing.value = it })
                    "Guide" -> GuideScreen(link, choose) { side = "Settings" }
                    "Chat" -> ChatScreen(app, draft, { draft = it }, mood, onGuide = { side = "Guide" }, onSpeak = { startActivity(Intent(this@MainActivity, VoiceActivity::class.java)) })
                    "Today" -> TodayScreen(app)
                    "Tasks" -> TasksScreen(app, say)
                    "Memory" -> MemoryScreen(app, say)
                    else -> ActivityScreen(app)
                } }
            }
        }
        pairing.value?.let { PairDialog(app, it) { message -> pairing.value = null; message?.let(say) } }
        if (badLink.value) AlertDialog({ badLink.value = false }, { TextButton({ badLink.value = false }) { Text("OK") } },
            title = { Text("This isn't a Molly pairing code") }, text = { Text("On Windows, open the Phone page and scan the code shown there.") })
    }
}

private val PAGES = listOf("Chat" to Icons.Chat, "Today" to Icons.Today, "Tasks" to Icons.Tasks, "Memory" to Icons.Memory, "Activity" to Icons.Activity)

fun linkText(link: LinkState): String = when {
    !link.paired -> "On this phone only"
    link.online && link.paused -> "Windows connected, but paused"
    link.online -> "Connected to Windows"
    link.problem.isNotEmpty() -> link.problem
    else -> "Windows is unavailable"
}

val OPEN_JOB = setOf("waiting", "running")

fun jobText(job: Row, link: LinkState): String = when (job["status"]) {
    "running" -> "Windows is working on it"
    "waiting" -> when {
        !link.online -> "Waiting for Windows, which is unavailable"
        link.paused -> "Waiting for Windows, which is paused"
        else -> "Sent to Windows"
    }
    "failed" -> "Windows couldn't finish this. ${job.text("result")}".trim()
    "cancelled" -> "Cancelled"
    else -> "Answered by Windows"
}

/** One line of typing that grows. Enter on a keyboard or the Send key sends it. */
@Composable
fun Composer(text: String, onChange: (String) -> Unit, hint: String, onSend: () -> Unit, modifier: Modifier = Modifier) {
    OutlinedTextField(text, onChange, modifier, placeholder = { Text(hint) }, maxLines = 5, shape = RoundedCornerShape(26.dp),
        keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences, imeAction = ImeAction.Send),
        keyboardActions = KeyboardActions(onSend = { onSend() }))
}

@Composable
private fun PairDialog(app: MollyApp, pairing: Pairing, close: (String?) -> Unit) {
    var busy by remember { mutableStateOf(false) }
    var problem by remember { mutableStateOf("") }
    AlertDialog({ if (!busy) close(null) }, title = { Text("Connect to Windows?") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("Your tasks, reminders, chats, memories and activity will be shared between this phone and the computer that showed this code. Only continue if you just opened it on your own computer.")
                Text("Address: ${pairing.hosts.joinToString()}", style = MaterialTheme.typography.bodySmall)
                if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
                if (problem.isNotEmpty()) Text(problem, color = MaterialTheme.colorScheme.error)
            }
        },
        confirmButton = {
            TextButton({
                busy = true
                problem = ""
                app.scope.launch {
                    val wrong = app.link.pair(pairing)
                    app.mainExecutor.execute { busy = false; if (wrong == null) close("Connected to Windows") else problem = wrong }
                }
            }, enabled = !busy) { Text("Connect") }
        },
        dismissButton = { TextButton({ close(null) }, enabled = !busy) { Text("Cancel") } })
}
