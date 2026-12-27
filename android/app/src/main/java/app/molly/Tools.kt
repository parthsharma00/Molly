package app.molly

import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/** A problem to show the user as it is. */
class ToolError(message: String) : Exception(message)

/** A tool's message, plus the record it is about, so that "it" can be understood later. */
class Said(val text: String, val entity: Entity? = null)

private fun about(kind: String, row: Row, title: String = "title") = Entity(kind, row.text("id"), row.text(title))

/** [run] returns the message as a String, or a [Said]. [direct]: its message is the answer, shown exactly as it is. */
class Tool(val name: String, val about: String, val params: Map<String, String>, val required: List<String>,
           val readOnly: Boolean, val direct: Boolean = false, val run: (source: String, args: Map<String, String>) -> Any) {
    fun schema(): String = JSONObject().put("name", name).put("description", about).put("parameters", JSONObject()
        .put("type", "object").put("properties", JSONObject(params.mapValues { JSONObject().put("type", "string").put("description", it.value) }))
        .put("required", JSONArray(required))).toString()
}

/** Everything Molly can do on the phone. Every action goes through [run], which checks Stop and keeps the log. */
class Actions(private val store: Store) {
    data class Result(val ok: Boolean, val message: String, val entity: Entity? = null, val direct: Boolean = false)

    /** [token] is null only for the user's own taps, which Pause does not block. */
    fun run(name: String, args: Map<String, String?>, token: Control.Token?, source: String): Result {
        token?.check()
        val tool = tools[name] ?: return Result(false, "There is no tool called $name.")
        val given = args.filterKeys { it in tool.params }.mapNotNull { (k, v) -> v?.trim()?.takeIf { it.isNotEmpty() }?.let { k to it } }.toMap()
        val missing = tool.required - given.keys
        if (missing.isNotEmpty()) return Result(false, "Missing: ${missing.joinToString()}.")
        return try {
            val said = tool.run(source, given)
            val message = (said as? Said)?.text ?: said.toString()
            if (!tool.readOnly) store.log("action", message, JSONObject(given + mapOf("tool" to name, "source" to source)).toString())
            Result(true, message, (said as? Said)?.entity, tool.direct)
        } catch (e: ToolError) {
            Result(false, e.message!!)
        }
    }

    private fun listTool(name: String, about: String, run: () -> String) = Tool(name, about, emptyMap(), emptyList(), true) { _, _ -> run() }

    val tools: Map<String, Tool> = listOf(
        Tool("add_task", "Add something to the user's task list.",
            mapOf("title" to "Short task title, without the date", "when" to "When it is due, if stated. $WHEN_HELP", "notes" to "Extra detail, if any"),
            listOf("title"), false, direct = true) { source, a ->
            val task = store.create("task", "title" to a["title"], "notes" to (a["notes"] ?: ""), "due" to a["when"]?.let { strictWhen(it).due },
                "source" to source, "source_time" to nowIso())
            Said("Added task: ${describeTask(task)}", about("task", task))
        },
        Tool("update_task", "Change an open task's due date, name or notes. Use this, never delete_task, when the user corrects or moves a task.",
            mapOf("title" to "Words from the task's current title that identify it", "when" to "The new due date. $WHEN_HELP",
                "new_title" to "The new name, only if it changes", "notes" to "New notes, if any"), listOf("title"), false, direct = true) { _, a ->
            val task = find(store.tasks(), "title", a.getValue("title"), "open task")
            val change = buildList {
                a["when"]?.let { whenText ->
                    var found = strictWhen(whenText)
                    val old = task["due"]
                    if (!found.hasTime && old != null && old.length > 10)  // a new day keeps the old time
                        found = found.copy(at = found.at.toLocalDate().atTime(local(old).toLocalTime()), hasTime = true)
                    add("due" to found.due)
                }
                a["new_title"]?.let { add("title" to it) }
                a["notes"]?.let { add("notes" to it) }
            }
            if (change.isEmpty()) throw ToolError("Say what to change: the date, the name or the notes.")
            val changed = store.update("task", task.text("id"), *change.toTypedArray())
            Said("Updated task: ${describeTask(changed)}", about("task", changed))
        },
        listTool("list_tasks", "List all open tasks with due dates.") {
            store.tasks().let { if (it.isEmpty()) "You have no open tasks." else bullets("Open tasks:", it.map(::describeTask)) }
        },
        Tool("task_status", "", mapOf("title" to ""), listOf("title"), true) { _, a ->
            val task = find(store.tasks() + store.tasks("done"), "title", a.getValue("title"), "task")
            Said("${describeTask(task)} ${if (task["status"] == "done") "is done" else "is still open"}.", about("task", task))
        },
        Tool("complete_task", "Mark an open task as done.", mapOf("title" to "Words from the task title that identify it"), listOf("title"), false, direct = true) { _, a ->
            val task = find(store.tasks(), "title", a.getValue("title"), "open task")
            store.setTaskDone(task.text("id"), true)
            Said("Completed task: ${task["title"]}", about("task", task))
        },
        Tool("delete_task", "Delete an open task. Only when the user says to delete or remove it.", mapOf("title" to "Words from the task title that identify it"), listOf("title"), false, direct = true) { _, a ->
            val task = find(store.tasks(), "title", a.getValue("title"), "open task")
            store.delete("task", task.text("id"))
            "Deleted task: ${task["title"]}"
        },
        Tool("set_reminder", "Notify the user at a specific time.",
            mapOf("text" to "What to remind the user about", "when" to "$WHEN_HELP Include words like 'every day' only if the user said them."),
            listOf("text", "when"), false, direct = true) { source, a -> setReminder(source, a.getValue("text"), a.getValue("when")) },
        Tool("update_reminder", "Move a pending reminder to another time.", mapOf("text" to "Words from the reminder that identify it",
            "when" to "The new time. $WHEN_HELP"), listOf("text", "when"), false, direct = true) { _, a ->
            val reminder = find(store.reminders(), "text", a.getValue("text"), "reminder")
            var whenText = a.getValue("when")
            val found = parseWhen(parseRepeat(whenText).second)
            if (found != null && !found.hasTime)  // a new day keeps the old time
                whenText += " at " + local(reminder.text("due_at")).format(DateTimeFormatter.ofPattern("HH:mm"))
            val (due, repeat) = reminderTime(whenText)
            val changed = store.update("reminder", reminder.text("id"), "due_at" to due, "repeat" to (repeat ?: reminder["repeat"]))
            Said("Reminder changed: ${describeReminder(changed)}", about("reminder", changed, "text"))
        },
        listTool("list_reminders", "List pending reminders.") {
            store.reminders().let { if (it.isEmpty()) "You have no reminders set." else bullets("Reminders:", it.map(::describeReminder)) }
        },
        Tool("cancel_reminder", "Cancel a pending reminder.", mapOf("text" to "Words from the reminder that identify it"), listOf("text"), false, direct = true) { _, a ->
            val reminder = find(store.reminders(), "text", a.getValue("text"), "reminder")
            store.delete("reminder", reminder.text("id"))
            "Cancelled reminder: ${reminder["text"]}"
        },
        listTool("today", "Summarise overdue tasks, today's tasks and reminders, and the next 7 days.") {
            val view = Today(store)
            listOf("Overdue:" to view.overdue.map(::describeTask), "Due today:" to view.today.map(::describeTask),
                "Next 7 days:" to view.upcoming.map(::describeTask), "Reminders today:" to view.reminders.map(::describeReminder))
                .filter { it.second.isNotEmpty() }.joinToString("\n\n") { bullets(it.first, it.second) }
                .ifEmpty { "Nothing is due today or in the next 7 days." }
        },
        Tool("remember", "Permanently save a fact, only when the user asks you to remember it.", mapOf("fact" to "The fact, as a short standalone sentence"), listOf("fact"), false, direct = true) { source, a ->
            val fact = a.getValue("fact")
            if (store.memories().any { it["text"].equals(fact, true) }) "I already have that saved: $fact"
            else { store.create("memory", "text" to fact, "source" to source); "I'll remember: $fact" }
        },
        listTool("list_memories", "List saved facts about the user.") {
            store.memories().let { if (it.isEmpty()) "You haven't asked me to remember anything yet." else bullets("What you've asked me to remember:", it.map { m -> m.text("text") }) }
        },
        Tool("forget", "Delete a saved fact.", mapOf("fact" to "Words from the saved fact that identify it"), listOf("fact"), false, direct = true) { _, a ->
            val memory = find(store.memories(), "text", a.getValue("fact"), "memory")
            store.delete("memory", memory.text("id"))
            "Forgotten: ${memory["text"]}"
        },
        Tool("search_history", "Search past conversations with the user.", mapOf("query" to "A few keywords"), listOf("query"), true) { _, a ->
            val rows = store.searchMessages(a.getValue("query"), 8)
            if (rows.isEmpty()) "I found nothing in our past conversations about '${a["query"]}'."
            else bullets("From past conversations about '${a["query"]}':", rows.map {
                "${friendly(it.text("created_at"))}, ${if (it["role"] == "user") "you" else "Molly"}: ${it.text("text").split(Regex("\\s+")).joinToString(" ").take(200)}"
            })
        },
        Tool("search_whatsapp", "Explain where imported WhatsApp chats are.", mapOf("query" to "Keywords"), listOf("query"), true) { _, _ ->
            "Imported WhatsApp chats stay on your Windows computer. Search them on its Imported chats page."
        },
    ).associateBy { it.name }

    /** The few a small model handles reliably. Removing things is left to the exact commands. */
    val forModel = listOf("add_task", "update_task", "complete_task", "set_reminder", "update_reminder", "list_tasks", "list_reminders", "remember").map(tools::getValue)

    /** When a reminder next goes off, and how often it repeats. Both are read from the words in [whenText]. */
    private fun reminderTime(whenText: String): Pair<String, String?> {
        val (repeat, rest) = parseRepeat(whenText)
        val now = LocalDateTime.now()
        val found = strictWhen(if (repeat != null && rest.isBlank()) "9am" else rest)
        var at = found.at
        if (!found.hasTime) {
            at = at.toLocalDate().atTime(LocalTime.of(9, 0))
            if (at <= now && at.toLocalDate() == now.toLocalDate()) at = now.plusHours(1)
        }
        if (repeat != null) at = nextOccurrence(at, repeat, maxOf(now, at.minusSeconds(1)))
        val due = iso(at.atZone(ZoneId.systemDefault()).toInstant())
        if (at <= now) throw ToolError("${friendly(due).replaceFirstChar { it.uppercase() }} has already passed.")
        return due to repeat
    }

    private fun setReminder(source: String, text: String, whenText: String): Said {
        val (due, repeat) = reminderTime(whenText)
        val reminder = store.create("reminder", "text" to text, "due_at" to due, "repeat" to repeat, "source" to source, "source_time" to nowIso())
        return Said("Reminder set: " + describeReminder(reminder), about("reminder", reminder, "text"))
    }

    private companion object {
        const val WHEN_HELP = "Copy the user's own words for the time, such as 'tomorrow at 5pm' or 'in 20 minutes'. Do not convert it."
    }
}

/** For tool arguments, where the whole phrase must be understood. */
fun strictWhen(text: String): When {
    val found = parseWhen(text)
    val leftover = found?.rest?.replace(Regex("\\b(on|at|by|the|due|of|this|coming)\\b|\\W", RegexOption.IGNORE_CASE), "")
    if (found == null || leftover!!.isNotEmpty())
        throw ToolError("I could not understand the time '$text'. Try something like 'tomorrow at 5pm', 'in 20 minutes', 'friday' or '3 January 14:00'.")
    return found
}

/**
 * [given], the time as the model wrote it, checked against what the user said in [text]. The model is told to copy the
 * user's words. When it works out a date itself it is often wrong, so a date that matches nothing the user said is
 * replaced by their own words, or refused if they gave several. A port of users_time in molly/tools.py.
 */
fun usersTime(given: String, text: String, now: LocalDateTime = LocalDateTime.now()): String {
    var whenText = given
    val (repeat, bare) = parseRepeat(whenText)
    if (repeat != null && parseRepeat(text).first == null) whenText = bare.trim()  // it added "every day" by itself
    if (text.lowercase().contains(whenText.lowercase())) return whenText
    val said = mutableListOf<When>()
    var rest = parseRepeat(text).second
    for (i in 1..5) {
        val found = parseWhen(rest, now) ?: break
        if (said.none { it.at == found.at }) said.add(found)  // "Wednesday 30 December" names one day twice
        rest = found.rest
    }
    val meant = parseWhen(parseRepeat(whenText).second, now)
    // It matches, or the time was mentioned earlier in the conversation.
    if (said.isEmpty() || meant != null && said.any { it.at == meant.at && it.hasTime == meant.hasTime }) return whenText
    if (said.size > 1) throw ToolError("'$whenText' doesn't match any of the times the user mentioned. Copy their exact words.")
    val own = said[0].at.format(DateTimeFormatter.ofPattern(if (said[0].hasTime) "yyyy-MM-dd'T'HH:mm" else "yyyy-MM-dd"))
    return if (repeat != null && parseRepeat(whenText).first != null) "$repeat $own" else own
}

/** The one row matching [text]. Never guesses between several. */
private fun find(rows: List<Row>, key: String, text: String, what: String): Row {
    rows.firstOrNull { it["id"] == text }?.let { return it }
    val wanted = text.lowercase().trim(' ', '.', '"', '\'')
    fun words(s: String) = Regex("[\\p{L}\\p{N}_]+").findAll(s.lowercase()).map { it.value }.toSet()
    val target = words(wanted)
    val passes = listOf<(String) -> Boolean>(
        { it.lowercase() == wanted }, { target.isNotEmpty() && words(it).containsAll(target) }, { similarity(wanted, it.lowercase()) > 0.75 })
    for (pass in passes) {
        val matches = rows.filter { pass(it.text(key)) }
        if (matches.size == 1) return matches[0]
        if (matches.isNotEmpty())
            throw ToolError("More than one $what matches '$text': ${matches.take(5).joinToString("; ") { it.text(key) }}. Which one?")
    }
    throw ToolError("I could not find a $what matching '$text'.")
}

/** 0 to 1, from the longest shared runs of letters, as Python's difflib measures it. */
fun similarity(a: String, b: String): Double {
    fun shared(a: String, b: String): Int {
        var best = 0; var endA = 0; var endB = 0
        var previous = IntArray(b.length + 1)
        for (i in a.indices) {
            val row = IntArray(b.length + 1)
            for (j in b.indices) if (a[i] == b[j]) {
                row[j + 1] = previous[j] + 1
                if (row[j + 1] > best) { best = row[j + 1]; endA = i + 1; endB = j + 1 }
            }
            previous = row
        }
        if (best == 0) return 0
        return best + shared(a.take(endA - best), b.take(endB - best)) + shared(a.drop(endA), b.drop(endB))
    }
    return if (a.isEmpty() && b.isEmpty()) 1.0 else 2.0 * shared(a, b) / (a.length + b.length)
}

class Today(store: Store) {
    private val now = LocalDate.now()
    private val dated = store.tasks().filter { it["due"] != null }
    val overdue = dated.filter { isOverdue(it.text("due")) }
    val today = (dated - overdue.toSet()).filter { dueDay(it.text("due")) == now }
    val upcoming = dated.filter { dueDay(it.text("due")).let { d -> d > now && d <= now.plusDays(7) } }
    val reminders = store.reminders().filter { dueDay(it.text("due_at")) <= now }
    val empty get() = overdue.isEmpty() && today.isEmpty() && upcoming.isEmpty() && reminders.isEmpty()
}

fun describeTask(task: Row): String {
    val due = task["due"] ?: return task.text("title")
    return "${task["title"]} (${if (isOverdue(due)) "was due" else "due"} ${friendly(due)})"
}

fun describeReminder(r: Row) = "${r["text"]} (${friendly(r.text("due_at"))}${r["repeat"]?.let { ", $it" } ?: ""})"

private fun bullets(heading: String, items: List<String>) = heading + "\n" + items.joinToString("\n") { "- $it" }
