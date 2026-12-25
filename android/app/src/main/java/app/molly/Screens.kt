package app.molly

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import org.json.JSONObject

private val MollyApp.changes @Composable get() = store.version.collectAsState().value

/** Runs a tap through the same gate as typed commands. Taps still work while paused. */
private fun MollyApp.act(tool: String, vararg args: Pair<String, String>): Actions.Result =
    actions.run(tool, args.toMap(), null, "manual").also { if (it.ok) changed() }

// Chat
@Composable
fun ChatScreen(app: MollyApp, onSpeak: () -> Unit) {
    val version = app.changes
    val chat by app.assistant.conversation.collectAsState()
    val writing by app.assistant.writing.collectAsState()
    val paused by app.control.paused.collectAsState()
    val link by app.link.state.collectAsState()
    val voice by app.voice.state.collectAsState()
    var typed by rememberSaveable { mutableStateOf("") }
    var search by rememberSaveable { mutableStateOf<String?>(null) }
    val messages = remember(version, chat) { app.store.messages(chat) }
    val jobs = remember(version) { app.store.jobs() }.groupBy { it.text("message_id") }.mapValues { it.value.first() }
    val list = rememberLazyListState()
    val found = search?.let { q -> remember(version, q) { if (q.isBlank()) emptyList() else app.store.searchMessages(q) } }
    LaunchedEffect(messages.size, writing?.length, search == null) { if (search == null && messages.isNotEmpty()) list.scrollToItem(messages.size) }

    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp), Arrangement.End) {
            TextButton({ search = if (search == null) "" else null }) { Text(if (search == null) "Search chats" else "Close search") }
            TextButton({ search = null; app.assistant.newChat() }) { Text("New chat") }
        }
        if (search != null) OutlinedTextField(search!!, { search = it }, Modifier.fillMaxWidth().padding(16.dp, 0.dp, 16.dp, 8.dp), label = { Text("Search every chat") }, singleLine = true)
        LazyColumn(Modifier.weight(1f).fillMaxWidth(), list, contentPadding = PaddingValues(16.dp, 8.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (found != null) {
                if (found.isEmpty() && search!!.isNotBlank()) item { Quiet("Nothing matches.") }
                items(found, { it.text("id") }) { m ->
                    Column(Modifier.fillMaxWidth()) {
                        Quiet("${if (m["role"] == "user") "You" else "Molly"}, ${friendly(m.text("created_at"))}")
                        Text(m.text("text"), maxLines = 6)
                        TextButton({ app.assistant.conversation.value = m.text("conversation_id"); search = null }, contentPadding = PaddingValues(0.dp)) { Text("Open chat") }
                    }
                }
                return@LazyColumn
            }
            if (messages.isEmpty()) item {
                Column(Modifier.padding(vertical = 24.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("What can I help with?", style = MaterialTheme.typography.headlineSmall)
                    Quiet("Try \"add task finish lab report by Friday\" or \"remind me to call mum at 7pm\". Type \"help\" to see everything that works offline.")
                }
            }
            items(messages, { it.text("id") }) { m -> Bubble(app, m, jobs[m.text("id")], link, paused) }
            item(key = "end") { writing?.let { Bubble(it.ifEmpty { "Thinking on this phone…" }, false) } }
        }
        val job = jobs.values.firstOrNull { it["conversation_id"] == chat && it["status"] in OPEN_JOB }
        val busy = writing != null || voice.speaking || job?.get("status") == "running"
        val send = { if (app.assistant.submit(typed, "typed")) typed = "" }
        Row(Modifier.padding(12.dp, 8.dp), Arrangement.spacedBy(8.dp), Alignment.CenterVertically) {
            Composer(typed, { typed = it }, if (paused) "Paused. Type \"resume\"" else "Message Molly", send, Modifier.weight(1f))
            when {
                busy -> FilledIconButton({ app.assistant.interrupt(); if (job?.get("status") == "running") app.assistant.cancelJob(job) }, Modifier.size(52.dp),
                    colors = IconButtonDefaults.filledIconButtonColors(MaterialTheme.colorScheme.error, MaterialTheme.colorScheme.onError)) { Icon(Icons.Stop, "Stop") }
                typed.isNotBlank() -> FilledIconButton(send, Modifier.size(52.dp)) { Icon(Icons.Send, "Send") }
                else -> FilledIconButton(onSpeak, Modifier.size(52.dp), enabled = !paused) { Icon(Icons.Mic, "Speak") }
            }
        }
    }
}

@Composable
private fun Bubble(text: String, mine: Boolean) = Row(Modifier.fillMaxWidth(), if (mine) Arrangement.End else Arrangement.Start) {
    Surface(Modifier.widthIn(max = 320.dp), RoundedCornerShape(18.dp),
        if (mine) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceContainer) {
        SelectionContainer { Text(text.replace("**", ""), Modifier.padding(14.dp, 10.dp)) }
    }
}

@Composable
private fun Bubble(app: MollyApp, m: Row, job: Row?, link: LinkState, paused: Boolean) = Column {
    Bubble(m.text("text"), m["role"] == "user")
    if (job != null) Column(Modifier.fillMaxWidth().padding(top = 4.dp), horizontalAlignment = Alignment.End) {
        Quiet(jobText(job, link))
        Row {
            if (job["status"] in OPEN_JOB) TextButton({ app.assistant.cancelJob(job) }) { Text("Cancel") }
            if (job["status"] == "waiting" && !paused && app.llm.ready && !app.assistant.needsWindows(m.text("id"))) TextButton({ app.assistant.answerHere(job) }) { Text("Answer on phone") }
            if (job["status"] == "failed" && !paused) TextButton({ app.assistant.sendAgain(job) }) { Text("Send again") }
        }
    }
}

// Today and Tasks
@Composable
fun TodayScreen(app: MollyApp) {
    val version = app.changes
    val view = remember(version) { Today(app.store) }
    Page {
        if (view.empty) item { Quiet("Nothing is due today or in the next 7 days.") }
        section("Overdue", view.overdue) { TaskRow(app, it) }
        section("Due today", view.today) { TaskRow(app, it) }
        section("Reminders today", view.reminders) { ReminderRow(app, it) }
        section("Next 7 days", view.upcoming) { TaskRow(app, it) }
    }
}

@Composable
fun TasksScreen(app: MollyApp, say: (String) -> Unit) {
    val version = app.changes
    var done by rememberSaveable { mutableStateOf(false) }
    var editing by remember { mutableStateOf<Row?>(null) }
    val tasks = remember(version, done) { app.store.tasks(if (done) "done" else "open") }
    val reminders = remember(version) { app.store.reminders() }
    Page {
        item { AddRow("Add a task, such as \"pay rent by Friday\"") { text ->
            val route = taskRoute(text)
            if (route.tool == null) false.also { say(route.reply!!) }
            else app.act(route.tool, *route.args.toList().toTypedArray()).also { if (!it.ok) say(it.message) }.ok
        } }
        item { AddRow("Add a reminder, such as \"call mum at 7pm\"") { text ->
            val route = reminderRoute(text)
            if (route.tool == null) false.also { say(route.reply!!) }
            else app.act(route.tool, *route.args.toList().toTypedArray()).also { say(it.message) }.ok
        } }
        section("Reminders", reminders) { ReminderRow(app, it) }
        item { Row(Modifier.padding(top = 8.dp), Arrangement.spacedBy(8.dp)) {
            FilterChip(!done, { done = false }, { Text("Open") })
            FilterChip(done, { done = true }, { Text("Done") })
        } }
        if (tasks.isEmpty()) item { Quiet(if (done) "No finished tasks yet." else "No open tasks.") }
        items(tasks, { it.text("id") }) { TaskRow(app, it) { editing = it } }
    }
    editing?.let { EditTask(app, it, say) { editing = null } }
}

@Composable
private fun TaskRow(app: MollyApp, task: Row, edit: (() -> Unit)? = null) = Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
    val done = task["status"] == "done"
    Checkbox(done, { now ->
        app.store.setTaskDone(task.text("id"), now)
        app.store.log("action", (if (now) "Completed task: " else "Reopened task: ") + task["title"])
        app.changed()
    })
    Column(Modifier.weight(1f)) {
        Text(task.text("title"), textDecoration = if (done) TextDecoration.LineThrough else null)
        task["due"]?.let { Text(friendly(it), style = MaterialTheme.typography.bodySmall,
            color = if (!done && isOverdue(it)) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant) }
        if (task.text("notes").isNotEmpty()) Quiet(task.text("notes"))
    }
    if (edit != null) TextButton(edit) { Text("Edit") }
}

@Composable
private fun ReminderRow(app: MollyApp, r: Row) = Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
    Column(Modifier.weight(1f)) {
        Text(r.text("text"))
        Quiet(friendly(r.text("due_at")) + (r["repeat"]?.let { ", $it" } ?: ""))
    }
    TextButton({
        app.store.delete("reminder", r.text("id"))
        app.store.log("action", "Cancelled reminder: ${r["text"]}")
        app.changed()
    }) { Text("Cancel") }
}

@Composable
private fun EditTask(app: MollyApp, task: Row, say: (String) -> Unit, close: () -> Unit) {
    var title by remember { mutableStateOf(task.text("title")) }
    var notes by remember { mutableStateOf(task.text("notes")) }
    var due by remember { mutableStateOf("") }
    var clear by remember { mutableStateOf(false) }
    var problem by remember { mutableStateOf("") }
    val id = task.text("id")
    AlertDialog(close, title = { Text("Edit task") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedTextField(title, { title = it }, label = { Text("Title") })
                OutlinedTextField(notes, { notes = it }, label = { Text("Notes") })
                Quiet("Due: ${if (clear) "no date" else task["due"]?.let(::friendly) ?: "no date"}")
                OutlinedTextField(due, { due = it; clear = false }, label = { Text("New due date, such as \"Friday 5pm\"") }, singleLine = true,
                    isError = problem.isNotEmpty(), supportingText = if (problem.isEmpty()) null else ({ Text(problem) }))
                Row {
                    if (task["due"] != null) TextButton({ clear = true; due = "" }) { Text("Remove date") }
                    TextButton({
                        app.store.delete("task", id)
                        app.store.log("action", "Deleted task: ${task["title"]}")
                        app.changed(); close(); say("Task deleted")
                    }) { Text("Delete task", color = MaterialTheme.colorScheme.error) }
                }
            }
        },
        confirmButton = { TextButton({
            try {
                // Only what was changed here, so an edit made on Windows meanwhile is kept.
                val values = buildList {
                    if (title.trim() != task["title"]) add("title" to title.trim())
                    if (notes.trim() != task.text("notes")) add("notes" to notes.trim())
                    if (due.isNotBlank()) add("due" to strictWhen(due).due) else if (clear) add("due" to null)
                }
                if (values.isNotEmpty()) {
                    app.store.update("task", id, *values.toTypedArray())
                    app.store.log("action", "Edited task: ${title.trim()}")
                    app.changed()
                }
                close()
            } catch (e: ToolError) { problem = e.message!! }
        }, enabled = title.isNotBlank()) { Text("Save") } },
        dismissButton = { TextButton(close) { Text("Cancel") } })
}

// Memory
@Composable
fun MemoryScreen(app: MollyApp, say: (String) -> Unit) {
    val version = app.changes
    var query by rememberSaveable { mutableStateOf("") }
    val rows = remember(version, query) { app.store.memories(query) }
    Page {
        item { AddRow("Add something to remember") { app.act("remember", "fact" to it).also { r -> say(r.message) }.ok } }
        item { OutlinedTextField(query, { query = it }, Modifier.fillMaxWidth(), label = { Text("Search memory") }, singleLine = true) }
        if (rows.isEmpty()) item { Quiet(if (query.isBlank()) "Nothing saved yet. Molly only remembers what you ask it to." else "Nothing matches.") }
        items(rows, { it.text("id") }) { m ->
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text(m.text("text"), Modifier.weight(1f))
                TextButton({
                    app.store.delete("memory", m.text("id"))
                    app.store.log("action", "Forgotten: ${m["text"]}")
                    app.changed()
                }) { Text("Forget") }
            }
        }
    }
}

// Activity
@Composable
fun ActivityScreen(app: MollyApp) {
    val version = app.changes
    val link by app.link.state.collectAsState()
    val rows = remember(version) { app.store.activities() }
    val conflicts = remember(version) { app.store.conflicts() }
    val jobs = remember(version) { app.store.jobs().filter { it["status"] in OPEN_JOB } }
    Page {
        section("Changed on both devices", conflicts) { Conflict(app, it) }
        section("Waiting on Windows", jobs) { job ->
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) { Text(job.text("request"), maxLines = 3); Quiet(jobText(job, link)) }
                TextButton({ app.assistant.cancelJob(job) }) { Text("Cancel") }
            }
        }
        if (rows.isEmpty()) item { Quiet("Nothing yet.") }
        section("History", rows) { a ->
            Column(Modifier.fillMaxWidth()) {
                Text(a.text("summary"), color = if (a["status"] == "error") MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface)
                Quiet("${friendly(a.text("created_at"))}, on ${if (a["device_id"] == app.store.deviceId) "this phone" else "Windows"}")
            }
        }
    }
}

private val FIELD_NAMES = mapOf("title" to "Title", "text" to "Text", "notes" to "Notes", "due" to "Due", "due_at" to "Time", "status" to "Status", "repeat" to "Repeats")

@Composable
private fun Conflict(app: MollyApp, c: Row) = OutlinedCard(Modifier.fillMaxWidth()) {
    fun who(device: String?) = if (device == app.store.deviceId) "this phone" else "Windows"
    fun show(field: String, value: String?) = when { value.isNullOrEmpty() -> "nothing"; field == "due" || field == "due_at" -> friendly(value); else -> value }
    val fields = JSONObject(c.text("fields"))
    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(c.text("label"), style = MaterialTheme.typography.titleSmall)
        for (field in fields.keys().asSequence().filter { it in FIELD_NAMES }) {
            val v = fields.getJSONObject(field)
            Text("${FIELD_NAMES[field]}: kept \"${show(field, v.stringOrNull("kept"))}\" from ${who(c["kept_device"])}. The other was \"${show(field, v.stringOrNull("other"))}\" from ${who(c["other_device"])}.")
        }
        Row {
            TextButton({ app.store.resolveConflict(c.text("id"), false); app.changed() }) { Text("Keep this") }
            TextButton({ app.store.resolveConflict(c.text("id"), true); app.changed() }) { Text("Use the other") }
        }
    }
}

// Shared pieces
@Composable
fun Quiet(text: String) = Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)

@Composable
fun Page(content: LazyListScope.() -> Unit) =
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp, 8.dp, 16.dp, 24.dp), verticalArrangement = Arrangement.spacedBy(10.dp), content = content)

private fun LazyListScope.section(title: String, rows: List<Row>, row: @Composable (Row) -> Unit) {
    if (rows.isEmpty()) return
    item(key = title) { Text(title, Modifier.padding(top = 8.dp), style = MaterialTheme.typography.titleMedium) }
    items(rows, { it.text("id") }) { row(it) }
}

/** [add] returns true once the text is used, which clears the box. */
@Composable
private fun AddRow(hint: String, add: (String) -> Boolean) {
    var text by rememberSaveable { mutableStateOf("") }
    val go = { if (text.isNotBlank() && add(text.trim())) text = "" }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        Composer(text, { text = it }, hint, go, Modifier.weight(1f))
        FilledTonalButton(go, enabled = text.isNotBlank()) { Text("Add") }
    }
}
