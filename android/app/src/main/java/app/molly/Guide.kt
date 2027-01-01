package app.molly

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import java.time.LocalTime

private val EXAMPLES = listOf("See your day" to "what's on today", "Add a task" to "add task finish lab report by Friday 5pm",
    "Set a reminder" to "remind me to call mum tomorrow at 7pm", "Save a note" to "remember that my studio group meets on Tuesdays")

private val SAY = listOf(
    "Your day and tasks" to listOf("what's on today", "add task finish lab report by Friday 5pm", "mark lab report as done", "list my tasks"),
    "Reminders" to listOf("remind me to call mum tomorrow at 7pm", "remind me every weekday at 9am to check email", "list reminders"),
    "Things to remember" to listOf("remember that my studio group meets on Tuesdays", "what do you remember"),
    "Music on this phone" to listOf("pause the music", "next song", "what's playing", "set the volume to 30 percent", "play Blinding Lights on Spotify"),
    "Answered by your laptop" to listOf("what's due this week", "how are my ads doing"))

private fun greeting(hour: Int) = when (hour) { in 4..11 -> "Good morning"; in 12..17 -> "Good afternoon"; else -> "Good evening" }

/** What an empty chat shows. Picking an example puts it in the box, ready to change or send. */
@Composable
fun Start(mood: Mood, choose: (String) -> Unit, guide: () -> Unit) = Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
    Presence(mood, Modifier.fillMaxWidth().height(130.dp))
    Text("${greeting(LocalTime.now().hour)}.\nWhat do you need?", style = MaterialTheme.typography.headlineLarge.copy(brush = Brush.linearGradient(Flow)), fontWeight = FontWeight.Bold)
    Quiet("Tap the mic and speak, or pick an example to put it in the box.")
    for ((title, text) in EXAMPLES) Card({ choose(text) }, Modifier.fillMaxWidth(), shape = RoundedCornerShape(18.dp),
        colors = CardDefaults.cardColors(MaterialTheme.colorScheme.surfaceContainerLow)) {
        Column(Modifier.padding(16.dp, 12.dp)) { Text(title, fontWeight = FontWeight.SemiBold); Quiet("“$text”") }
    }
    TextButton(guide) { Text("New to Molly? Open the guide") }
}

@Composable
fun GuideScreen(link: LinkState, choose: (String) -> Unit, settings: () -> Unit) = Page {
    item { Text("Molly keeps your tasks, reminders and notes, and answers questions. You talk to her in ordinary sentences.") }
    item { Title("Three ways to reach her") }
    item { Fact("Tap the mic in Chat", "It listens until you stop speaking. The microphone is off the rest of the time, unless you turn on hands-free.") }
    item { Fact("Hold the side button", "Works from any app, once Molly is your digital assistant. Settings has the steps.") { TextButton(settings) { Text("Settings") } } }
    item { Fact("Type in Chat", "Best for longer questions.") }
    item { Fact("Say \"Hey Molly\"", "Only if you turn on hands-free. The microphone then stays on, with a notification, and uses more battery. Settings shows which microphone is used.") { TextButton(settings) { Text("Settings") } } }
    item { Title("Things to say") }
    for ((title, phrases) in SAY) {
        item { Quiet(title) }
        items(phrases, { "$title $it" }) { phrase -> Fact("“$phrase”") { TextButton({ choose(phrase) }) { Text("Try") } } }
    }
    item { Title("Working with your laptop") }
    item {
        if (link.paired) Fact("Connected to ${link.name}", "Tasks, reminders, chats and notes stay the same on both. Harder questions go to your laptop while it's on.")
        else Fact("Not connected yet", "On your laptop, open Molly's Phone page, turn on the connection and choose Pair a phone. Then scan the code with this phone's camera.")
    }
    item { Fact("Updates", "When your laptop has a newer phone app, an Update button appears at the top of the screen. Nothing installs until you press it.") }
    item { Title("Good to know") }
    item { Fact("Incoming calls", "Molly can say who is calling, and answer or decline when you tell her. Both are off until you turn them on.") { TextButton(settings) { Text("Settings") } } }
    item { Fact("Pause stops everything", "Requests and reminders wait until you press Resume.") }
    item { Fact("The ribbon shows what she's doing", "Rose means she's hearing you, blue means she's speaking, all the colours moving fast mean she's thinking, and a flat grey line means she's paused.") }
}

@Composable
private fun Title(text: String) = Text(text, Modifier.padding(top = 14.dp), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)

@Composable
private fun Fact(title: String, about: String = "", action: @Composable () -> Unit = {}) = Tile {
    Column(Modifier.weight(1f).padding(vertical = 6.dp)) { Text(title); if (about.isNotEmpty()) Quiet(about) }
    action()
}

/** One item on a list. */
@Composable
fun Tile(modifier: Modifier = Modifier, start: Dp = 16.dp, content: @Composable RowScope.() -> Unit) =
    Surface(modifier.fillMaxWidth(), RoundedCornerShape(16.dp), MaterialTheme.colorScheme.surfaceContainerLow) {
        Row(Modifier.heightIn(min = 56.dp).padding(start, 6.dp, 8.dp, 6.dp), verticalAlignment = Alignment.CenterVertically, content = content)
    }
