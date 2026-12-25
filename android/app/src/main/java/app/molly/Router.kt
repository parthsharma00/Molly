package app.molly

import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

/*
 * Instant commands, with no model. A port of molly/router.py, checked by shared/command-cases.json.
 * Patterns must match the whole phrase, so open questions are never mistaken for commands.
 */

/** [reply] is a direct answer. [pending] means the reply asks for what that action still needs. */
data class Route(val tool: String? = null, val args: Map<String, String> = emptyMap(), val reply: String? = null,
                 val pending: Pair<String, Map<String, String>>? = null)

const val HELP = """These work with no internet, no Windows and no language model:

Tasks: "add task finish lab report by Friday 5pm", "list my tasks", "mark lab report as done", "delete task lab report"
Reminders: "remind me to call mum tomorrow at 7pm", "remind me every weekday at 9am to check email", "list reminders", "cancel reminder call mum"
Your day: "what's on today"
Memory: "remember that my studio group meets on Tuesdays", "what do you remember", "forget studio group"
History: "search history for lab report"
Control: "stop", "resume"

Anything else goes to a language model, on Windows or on this phone."""

private val I = setOf(RegexOption.IGNORE_CASE)
private val IS = setOf(RegexOption.IGNORE_CASE, RegexOption.DOT_MATCHES_ALL)
private val FILLER = Regex("^(?:(?:hey|hi|ok|okay)\\s+molly|molly|can you|could you|would you|will you|please)\\b[\\s,.!]*", I)
private val STOP = Regex("(?:stop|halt)(?: (?:everything|all|now|it|that|molly))*|cancel everything", I)
private val RESUME = Regex("resume(?: molly| everything)?", I)

private const val MY = "(?:(?:all |of )*(?:my|the) )?(?:open |pending )?"
private const val SHOW = "(?:(?:list|show|show me|read|read me|tell me|what are|what're) )"
private val SIMPLE = listOf(
    "$SHOW?$MY(?:tasks|to-?dos|to-?do list|task list)" to "list_tasks",
    "what (?:tasks )?do i have to do" to "list_tasks",
    "$SHOW?${MY}reminders" to "list_reminders",
    ("(?:what(?:'s| is)|what do i have)(?: on| due| happening)?(?: for)? today|(?:my |daily |today's )?(?:briefing|agenda)" +
        "|what(?:'s| is) on my (?:plate|agenda)(?: today)?|brief me") to "today",
    "what do you (?:remember|know)(?: about me)?|(?:list|show) (?:my |your )?memories" to "list_memories",
).map { Regex(it.first, I) to it.second }
private val WITH_TEXT = listOf(
    Triple("(?:mark|set) (?:the )?(?:task )?(.+?)(?: task)? (?:as |to )?(?:done|complete|completed|finished)", "complete_task", "title"),
    Triple("(?:complete|finish|tick off|check off) (?:the |my )?task:? (.+)", "complete_task", "title"),
    Triple("(?:delete|remove|cancel) (?:the |my )?task:? (.+)", "delete_task", "title"),
    Triple("(?:delete|remove|cancel) (?:the |my )?reminder:?(?: (?:to|about|for))? (.+)", "cancel_reminder", "text"),
    Triple("remember(?: that)?:? (?!to\\b|when\\b|how\\b|what\\b|the time\\b)(.+)", "remember", "fact"),
    Triple("forget (?:that |about )(.+)", "forget", "fact"),
    Triple("(?:search|look in|check) (?:my |the )?whats ?app(?: chats| messages)?(?: for| about)? (.+)", "search_whatsapp", "query"),
    Triple("search (?:my |our |the )?(?:chat |conversation )?(?:history|conversations|chats)(?: for| about)? (.+)", "search_history", "query"),
).map { Triple(Regex(it.first, IS), it.second, it.third) }
private val ADD_TASK = listOf(
    "(?:at|ad|had|and) (?:a )?task\\b[:,]?\\s*(.+)",
    "(?:add|create|make|new)(?: a| an)?(?: new)? (?:task|to-?do)\\b(?: called| to)?[:,]?\\s*(.+)",
    "(?:task|to-?do)[:,]\\s*(.+)",
    "(?:add|put) (.+?) (?:to|on|in) (?:my |the )?(?:tasks|task list|to-?dos|to-?do list|list of tasks)(.*)",
).map { Regex(it, IS) }
private val REMIND = Regex("(?:remind me|set (?:a |an )?reminder|(?:add|create) (?:a |an )?reminder)\\b[:,]?\\s*(.*)", IS)

fun clean(raw: String): String {
    var text = raw.trim().replace('\u2019', '\'')
    while (true) {
        val stripped = FILLER.replaceFirst(text, "")
        if (stripped == text) break
        text = stripped
    }
    return text.trim().trimEnd('.', '!', '?').trim()
}

fun isStop(text: String) = STOP.matches(clean(text))
fun isResume(text: String) = RESUME.matches(clean(text))

/** The command in [raw], or null if it needs a language model. */
fun route(raw: String, now: LocalDateTime = LocalDateTime.now()): Route? {
    val text = clean(raw)
    if (Regex("help|(?:what can you do|commands)", I).matches(text)) return Route(reply = HELP)
    if (Regex("what(?:'s| is) the time(?: now)?|what time is it(?: now)?", I).matches(text)) return Route(reply = "It's ${clockText(now)}.")
    if (Regex("what(?:'s| is) (?:the|today's) date(?: today)?|what day is it(?: today)?", I).matches(text))
        return Route(reply = "It's ${now.format(DateTimeFormatter.ofPattern("EEEE, d MMMM yyyy", Locale.ENGLISH))}.")
    SIMPLE.firstOrNull { it.first.matches(text) }?.let { return Route(it.second) }
    REMIND.matchEntire(text)?.let { return reminderRoute(it.groupValues[1], now) }
    for (pattern in ADD_TASK) pattern.matchEntire(text)?.let { return taskRoute(it.groupValues[1] + it.groupValues.getOrElse(2) { "" }, now) }
    for ((pattern, tool, arg) in WITH_TEXT)
        pattern.matchEntire(text)?.let { return Route(tool, mapOf(arg to it.groupValues[1].trim(' ', '"', '\''))) }
    return null
}

private fun stamp(found: When) = found.at.format(DateTimeFormatter.ofPattern(if (found.hasTime) "yyyy-MM-dd'T'HH:mm" else "yyyy-MM-dd"))
private fun capital(text: String) = text.replaceFirstChar { it.uppercase() }

fun taskRoute(body: String, now: LocalDateTime = LocalDateTime.now()): Route {
    val found = parseWhen(body, now)
    val title = found?.rest ?: body.trim()
    if (title.isEmpty()) return Route(reply = "What should the task be called?", pending = "add_task" to emptyMap())
    return Route("add_task", mapOf("title" to capital(title)) + if (found != null) mapOf("when" to stamp(found)) else emptyMap())
}

fun reminderRoute(body: String, now: LocalDateTime = LocalDateTime.now()): Route {
    val (repeat, rest) = parseRepeat(body)
    val found = parseWhen(rest, now)
    val subject = (found?.rest ?: rest).trim().replace(Regex("^(?:to|that|about|of|for)\\s+", I), "").replace(Regex("\\s+(?:to|at|on)$"), "")
    if (subject.isEmpty()) return Route(reply = "What should I remind you about?", pending = "set_reminder" to emptyMap())
    if (found == null && repeat == null)
        return Route(reply = "When should I remind you? For example: \"remind me to $subject tomorrow at 9am\".", pending = "set_reminder" to mapOf("text" to capital(subject)))
    val at = if (found != null) stamp(found) else "9am"
    return Route("set_reminder", mapOf("text" to capital(subject), "when" to if (repeat != null) "$repeat $at" else at))
}
