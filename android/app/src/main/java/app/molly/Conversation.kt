package app.molly

import org.json.JSONObject
import java.time.LocalDateTime

/*
 * Working out what a message means in the light of the conversation so far. No model, no storage of its own.
 * A port of molly/conversation.py, checked by shared/conversation-cases.json, so change them together.
 *
 * The one difference: Claude Code and its sessions live on Windows. A request about them is handed to Windows
 * (the tool "ask_windows"), which understands it again with what it knows. The phone only remembers that the
 * topic is Claude Code, so "the second one" or "did it finish?" goes the same way.
 */

private const val ENTITY_TURNS = 4  // how long "it" can still mean the last thing mentioned
const val ASK_WINDOWS = "ask_windows"
private val TOPIC_OF_TOOL = mapOf("task" to "tasks", "reminder" to "reminders")

/** The record "it" can mean: task, reminder, or "claude" for whatever Windows last talked about. */
data class Entity(val kind: String, val id: String, val title: String)

data class ConversationState(
    var topic: String? = null,
    var pendingAction: String? = null,  // waiting for the user's answer before this can run
    var pendingArguments: Map<String, String> = emptyMap(),
    var lastToolResult: String? = null,
    var lastEntity: Entity? = null,
    var corrections: Map<String, String> = emptyMap(),  // what was heard -> the app it means
    var lastRequest: String? = null,  // the last full request, for "no, I meant ..."
    var question: Map<String, String>? = null,  // a clarification Molly asked: app, text, heard
    var turn: Int = 0,
    var entityTurn: Int = 0,
) {
    val entity: Entity? get() = if (turn - entityTurn <= ENTITY_TURNS) lastEntity else null

    fun dump(): String = JSONObject().put("topic", topic).put("pending_action", pendingAction).put("pending_arguments", JSONObject(pendingArguments))
        .put("last_tool_result", lastToolResult).put("corrections", JSONObject(corrections)).put("last_request", lastRequest)
        .put("entity", lastEntity?.let { JSONObject().put("kind", it.kind).put("id", it.id).put("title", it.title) })
        .put("question", question?.let { JSONObject(it) }).put("turn", turn).put("entity_turn", entityTurn).toString()

    companion object {
        private fun JSONObject.map(): Map<String, String> = keys().asSequence().associateWith { getString(it) }
        fun load(saved: String?): ConversationState {
            if (saved == null) return ConversationState()
            val o = JSONObject(saved)
            return ConversationState(o.stringOrNull("topic"), o.stringOrNull("pending_action"), o.getJSONObject("pending_arguments").map(),
                o.stringOrNull("last_tool_result"),
                o.optJSONObject("entity")?.let { Entity(it.getString("kind"), it.getString("id"), it.getString("title")) },
                o.getJSONObject("corrections").map(), o.stringOrNull("last_request"), o.optJSONObject("question")?.map(),
                o.getInt("turn"), o.getInt("entity_turn"))
        }
    }
}

/** [kind] is new, clarification, correction or follow_up. A [route] is certain enough to act on without the model. */
data class Understood(var kind: String, val text: String, val app: String? = null, val route: Route? = null, val soft: Boolean = false,
                      val topic: String? = null,  // when it isn't about an app
                      val more: List<Route> = emptyList())  // further commands in the same sentence

/** One tool call as it really went. */
data class Call(val name: String, val args: Map<String, String?>, val ok: Boolean, val message: String, val entity: Entity? = null)

// School and business services are connected on Windows, which holds their sign-ins and data.
private val ON_WINDOWS = setOf("edimension", "myportal", "email", "calendar", "meta_ads", "spreadsheet", "website")
// The other services, as molly/integrations.py describes them. None can do anything on the phone.
private val PLANNED = mapOf(
    "telegram" to "read or send Telegram messages",
)
private const val WHATSAPP = "Imported WhatsApp chats stay on your Windows computer. Search them on its Imported chats page. I can't see live messages or send any."
private const val NEEDS_WINDOWS = "runs on your Windows computer, so this needs the Molly app for Windows. Pair this phone with it in Settings."

private fun explain(app: String, again: String): String {
    if (app == "whatsapp") return WHATSAPP
    val can = PLANNED[app] ?: return "I don't have a connection for that."
    val label = APP_BY_ID.getValue(app).label
    if (again.isNotEmpty()) return "${if (again == "correction") "Got it" else "Yes"}, $label. That connection hasn't been built yet."
    return "My $label connection hasn't been built yet, so I can't $can."
}

private fun needsWindows(label: String, again: String) =
    if (again.isNotEmpty()) "${if (again == "correction") "Got it" else "Yes"}, $label. It $NEEDS_WINDOWS" else "$label $NEEDS_WINDOWS"

private val I = setOf(RegexOption.IGNORE_CASE)
private fun rx(pattern: String) = Regex(pattern, I)

private val FILLER_WORDS = rx("\\b(?:yes|yeah|yep|no|the|um|uh|please|i|mean|meant|said|say|it'?s|its|and|hey|hi|molly|ok|okay|what|how|about|is|in|" +
    "with|for|from|on|you|know|like|well|so|spelled|spelt|spelling|a|one|thing|app)\\b|[^\\p{L}\\p{N}_]")
private val NOT_X = rx("^(?:no|nope|sorry|wait|oh)?[\\s,.]*(?:it'?s |i said |i meant |that'?s )?not ([\\w\\s'-]{2,30}?)" +
    "(?:[,.;:!]+\\s*|\\s+)(?:but |it'?s |i (?:said|meant|mean) |rather )?(\\S.*)$")
private val MEANT = rx("^(?:no|nope|sorry|wait|oh|actually)?[\\s,.]*(?:i (?:said|meant|mean)|it'?s spel(?:led|t)|that'?s spel(?:led|t))[\\s:,]+(\\S.*)$")
private val YES = rx("(?:yes|yeah|yep|yup|sure|ok|okay|please do|do it|go ahead|turn it on|connect it|enable it|correct|right|exactly)(?:[\\s,]+(?:please|do it|do|turn it on|go ahead|connect it|molly))*")
private val NO = rx("(?:no|nope|nah|never ?mind|cancel(?: that| it)?|forget (?:it|that)|leave it|don'?t|no thanks|not now)(?:[\\s,]+(?:thanks|thank you|please|molly))*")
private val QUESTION = rx("^(?:who|what|when|where|why|how|which|is|are|am|can|could|do|does|did|will|would|should|explain|show|list|tell me|search)\\b|\\?\\s*$")
private val ASKS_SERVICE = rx("\\b(?:can|could|do|are|have|did|will|would) you\\b.*\\b(?:see|access|read|connect\\w*|check|open|reach|use|have|find|search|look|link\\w*)\\b" +
    "|\\b(?:my|any|unread|latest|new|recent)\\b|^(?:check|show|list|open|read|send|search|connect|find|look|get|message|post|sync)\\b")

private val ADD_BARE = rx("(?:i (?:want|need|would like|'d like) to )?(?:add|create|make|new)(?: me)?(?: a| an| another)?(?: new)? (?:task|to-?do)(?: for me| to my list)?")

private val DONE = rx("(?:i(?:'ve| have)?|we) (?:just )?(?:finished|done|completed|did)(?: with)? (?:it|that)(?: (?:already|now))?|(?:mark|tick) (?:it|that)" +
    "(?: as| off)?(?: done| complete| completed| finished)?|(?:it|that)(?:'s| is) (?:done|finished|complete)(?: now)?")
private val DELETE = rx("(?:actually[,\\s]+)?(?:delete|remove|cancel|scrap|drop|stop|end) (?:it|that|this)(?: (?:task|reminder|one|session|run))?")
private val RENAME = rx("(?:actually[,\\s]+)?(?:call|name|rename) (?:it|that) (?:to )?[\"']?(.+?)[\"']?(?: instead)?")
private val STATUS = rx("(?:so[,\\s]+|and[,\\s]+)?(?:(?:did|has|have|is|are|was) (?:it|that|this|they|claude|the (?:session|task|run|job))(?: \\w+){0,2}? ?" +
    "(?:finish\\w*|done|completed?|ready|working|running|over|going|work)?(?: yet| now| already)?" +
    "|how(?:'s| is) (?:it|that|claude|the session)(?: going| doing| getting on| coming along)?|what(?:'s| is) (?:the|its) (?:status|progress)" +
    "|any (?:progress|updates?|news)(?: on (?:it|that))?|(?:it|that) (?:finished|done)(?: yet)?)")
private val LEAD = rx("^(?:no|nope|oh|wait|sorry|actually|hmm|i mean(?:t)?|i said|rather|(?:can|could) you|please|(?:make|change|move|push|shift|set|reschedule|do) (?:it|that|this|" +
    "the (?:due )?(?:date|deadline|time|task|reminder))(?: due)?(?: back)?(?: (?:to|for|until|by|on))?|let'?s (?:say|do|make it)|it'?s due|due)\\b[\\s,.]*")
private val TAIL = rx("[\\s,]*\\b(?:instead|actually|rather|please|then)\\s*$")
private val MOVE_NAMED = rx("(?:actually[,\\s]+)?(?:change|move|push|reschedule|shift|postpone) (?:the |my )?(.+?)(?:'s)?(?: (?:task|deadline|due date|date))*" +
    "(?: back)? (?:to|until|for) (.+)")

private val WHICH_ONE = rx("(?:which|what)(?: one| session)(?:s)? (?:was|is|were|did|had|has|talked|mentioned|dealt|where|that)(?: (?:it|we|i|you))?" +
    "(?: (?:about|with|on|for|to do with|mention\\w*|have|had|talk\\w* about))* .+" +
    "|(?:find |show me |open )?the (?:one|session) (?:about|with|on|for|where|that)(?: (?:was|is|had|talked|mentioned|about|we|i))* .+")
// "... and remind me to ...": a second command, not more of the first one's text.
private val SECOND_COMMAND = rx(",?\\s+and\\s+(?:then\\s+|also\\s+|please\\s+)*(?=(?:remind me|set (?:a |an )?reminder|add |create |put |mark |delete |cancel |list |show |" +
    "what'?s |remember that |search )\\b)")
private val TASK_WORDS = rx("\\b(?:tasks?|to-?dos?|to do|deadlines?|due|urgent|overdue|reminders?)\\b")

private val ORDINALS = "first second third fourth fifth sixth seventh eighth ninth tenth".split(" ") + listOf("last", "latest", "top")
private val PICK = rx("(?:what (?:about|was|is|happened in)|how about|tell me (?:more )?about|show(?: me)?|open|summari[sz]e|and)?\\s*(?:the |number |#)*" +
    "(?:${ORDINALS.joinToString("|")}|\\d{1,2})(?: (?:one|session|project))?(?: about| doing)?")
private val MORE = rx("(?:what (?:was|is) (?:it|that|that one) (?:about|doing)|tell me more(?: about (?:it|that))?|more details?|what did (?:it|that) (?:do|say))")
private val REVIEW = rx("(?:(?:have|get|let|ask) (?:another|a second|a different) (?:claude )?(?:session|one|claude) (?:to )?)?(?:review|check) (?:it|that)(?: please)?")
private val TELL = rx("(?:and |then |now )?(?:tell|ask|get|have) (?:it|that session|the session|them) (?:to )?(.+)")

// Claude Code
private const val CC = "claude(?: code)?"
private val LIST_SESSIONS = rx("\\b(?:sessions?|chats?|history|runs|projects?)\\b")
private val SEARCH_SESSIONS = rx("(?:search|look (?:in|through)|find|check)(?: in| through)? (?:my |all (?:my )?|the )?$CC(?: sessions?| history| chats?)*(?: for| about| where i| that mention\\w*)+ .+" +
    "|(?:find|which|what) (?:the |my )?$CC (?:sessions?|chats?) (?:is |was |were |that |i |we |did |talked |mention\\w* |worked |about |on |for |where )+.+")
private val START_WORK = rx("(?:ask|tell|get|have|use|let) $CC (?:to )?.+" +
    "|(?:start|launch|open|run|create|spin up) (?:a |another |new )*$CC(?: session)? (?:to |that will |which will |for ).+")
private val CONNECT = rx("(?:please )?(?:connect|turn on|enable|link|set up)(?: to)?(?: my| the)? $CC(?: (?:sessions?|history|integration|connection))?")
private val DISCONNECT = rx("(?:please )?(?:disconnect|turn off|disable|unlink)(?: from)?(?: my| the)? $CC(?: (?:sessions?|history|integration|connection))?")
private val WHICH = rx("^(?:which|how many|what) (?!is an? |are )")
// Questions only Windows can answer in full. Anything due is on the phone too, as tasks.
private val SCHOOL = rx("^(?:(?:did|have|has) (?:any |my |the )*deadlines? (?:been )?(?:change|move)\\w*\\b|(?:what|any|are there any) new (?:assignments?|homework|(?:school )?announcements?)\\b" +
    "|when am i free\\b|what (?:should|shall) i (?:work|focus) on\\b|how (?:are|did) my ads\\b)")
private val FIRST = rx("(?:the )?(?:first|former)(?: one)?")
private val SECOND = rx("\\bcloud\\b|second|latter")
private val IT_WORDS = rx("\\b(?:it|that|they|them|those|these|this|he|she|(?:which|the|that|another) (?:one|other)s?)\\b")
private val SPACES = Regex("\\s+")

private class Reading(val state: ConversationState, val paired: Boolean, val now: LocalDateTime) {
    /** A message for Claude: to Windows when paired, else say plainly that it needs Windows. */
    fun claude(kind: String, text: String, again: String = "") =
        Understood(kind, text, "claude_code", if (paired) Route(ASK_WINDOWS) else Route(reply = needsWindows("Claude Code", again)))

    /** The same for a service that is connected on Windows. */
    fun service(text: String, app: String?, again: String) = Understood("new", text, app, topic = if (app == null) "school" else null,
        route = if (paired) Route(ASK_WINDOWS) else Route(reply = needsWindows(if (app == null) "Checking school and calendars" else APP_BY_ID.getValue(app).label, again)))

    fun understand(raw: String): Understood {
        val said = joinSpelling(clean(raw))
        val question = state.question

        // An answer to Molly's own question about a name.
        if (question != null) {
            val named = findName(said, question["app"])
            val rest = question.getValue("text")
            if (YES.matches(said) || FIRST.matches(said) || (named != null && named.app.id in listOf("claude", "claude_code") && !REAL_CLOUD.containsMatchIn(said))) {
                val label = APP_BY_ID.getValue(question.getValue("app")).label
                val fixed = rx("\\b${Regex.escape(question.getValue("heard"))}\\b").replace(rest, label)
                return request(fixed, question["app"]).also { it.kind = "clarification" }
            }
            if (NO.matches(said) || SECOND.containsMatchIn(said)) return Understood("clarification", "$rest (I mean cloud computing, not Claude)")
        }

        // "Not cloud, Claude" repeats the last request with the right name.
        val notX = NOT_X.matchAt(said, 0)
        val meant = notX ?: MEANT.matchAt(said, 0)
        if (meant != null) {
            val right = meant.groupValues.last()
            val found = findName(right, state.topic)
            if (found != null && FILLER_WORDS.replace(replaceName(right, found).replace(found.app.label, ""), "").isEmpty())
                return corrected(found, notX?.groupValues?.get(1) ?: "")
        }

        val found = findName(said, state.topic)
        if (found != null && !found.sure)
            return Understood("clarification", said, found.app.id, Route(reply = "Do you mean your ${found.app.label} sessions, or something in the cloud?"))
        val fixed = if (found != null) replaceName(said, found) else said

        if (found != null && FILLER_WORDS.replace(fixed.replace(found.app.label, ""), "").isEmpty()) return justNamed(found)  // just the name

        state.pendingAction?.let { pending -> answerPending(fixed, pending, state.pendingArguments)?.let { return it } }
        followUp(fixed)?.let { return it }
        return request(fixed, found?.app?.id)
    }

    /** Said "Claude" while talking about code sessions: Claude Code is meant. */
    private fun claudeApp(app: String): String = if (app == "claude" &&
        (state.topic == "claude_code" || rx("\\bcode\\b|\\bsessions?\\b").containsMatchIn(state.lastRequest ?: ""))) "claude_code" else app

    private fun corrected(found: NameMatch, wrong: String): Understood {
        val app = claudeApp(found.app.id)
        val label = APP_BY_ID.getValue(app).label
        var before = state.lastRequest ?: label
        if (wrong.isNotEmpty() && app != state.topic)
            before = rx("\\b${Regex.escape(wrong.trim())}(?: code)?\\b").replaceFirst(before, label)
        if (label.lowercase() !in before.lowercase()) before = "$before ($label)"
        return request(before, app, "correction").also { it.kind = "correction" }
    }

    private fun justNamed(found: NameMatch): Understood {
        val app = claudeApp(found.app.id)
        val label = APP_BY_ID.getValue(app).label
        val last = state.lastRequest
        if (state.topic == app && last != null) return request(last, app, "clarification").also { it.kind = "clarification" }
        // "What about Claude?" asks the same thing of another app.
        val text = if (app == "claude" || app == "claude_code") "Show my $label sessions" else "Check my $label"
        return request(text, app).also { it.kind = if (state.topic != null) "follow_up" else "new" }
    }

    /** The message as an answer to what Molly asked for, or null if the user has moved on. */
    private fun answerPending(text: String, pending: String, args: Map<String, String>): Understood? {
        if (NO.matches(text)) return Understood("follow_up", text, route = Route(reply = "Okay, I've left it."))
        if (route(text, now) != null || QUESTION.containsMatchIn(text) || (findName(text) != null && ASKS_SERVICE.containsMatchIn(text))) return null
        if (pending == "add_task") return Understood("follow_up", text, route = taskRoute(text, now))
        if (pending == "set_reminder") {
            if (args["text"].isNullOrEmpty()) return Understood("follow_up", text, route = reminderRoute(text, now))
            if (timeIn(text)) return Understood("follow_up", text, route = Route("set_reminder", args + ("when" to stripLead(text).first)))
            return Understood("follow_up", text, route = Route(
                reply = "I didn't catch a time in that. When should I remind you? For example, \"tomorrow at 9am\".", pending = pending to args))
        }
        return null
    }

    private fun followUp(text: String): Understood? {
        val entity = state.entity
        if (entity == null) return null
        val id = entity.id
        if (entity.kind == "claude") {
            // Windows holds the list, the runs and any question it asked, so it reads these itself.
            val answers = state.turn == state.entityTurn  // a bare yes or no only counts straight away
            val theirs = listOf(PICK, WHICH_ONE, STATUS, MORE, DELETE, REVIEW, TELL).any { it.matches(text) } || answers && (YES.matches(text) || NO.matches(text))
            return if (theirs) claude("follow_up", text) else null
        }
        fun go(tool: String, vararg args: Pair<String, String>) = Understood("follow_up", text, route = Route(tool, args.toMap()))
        if (STATUS.matches(text) && entity.kind == "task") return go("task_status", "title" to id)
        if (DELETE.matches(text) && !rx("\\b(?:stop|end)\\b").containsMatchIn(text))
            return if (entity.kind == "task") go("delete_task", "title" to id) else go("cancel_reminder", "text" to id)
        if (entity.kind == "task" && DONE.matches(text)) return go("complete_task", "title" to id)
        if (entity.kind == "task") RENAME.matchEntire(text)?.let { m ->
            return go("update_task", "title" to id, "new_title" to m.groupValues[1].replaceFirstChar { it.uppercase() })
        }
        // "Actually, Friday". A bare "Friday" only counts straight after the task was mentioned.
        val (time, marked) = stripLead(text)
        if (time.isNotEmpty() && (marked || state.turn - state.entityTurn <= 1) && timeIn(time)) {
            val u = if (entity.kind == "task") go("update_task", "title" to id, "when" to time) else go("update_reminder", "text" to id, "when" to time)
            return u.also { it.kind = "correction" }
        }
        return null
    }

    /** A request that stands on its own once names are right. */
    fun request(text: String, app: String? = null, again: String = ""): Understood {
        val parts = text.split(SECOND_COMMAND)
        if (parts.size > 1) {
            val routes = parts.map { route(it, now) }
            if (routes.all { it?.tool != null }) return Understood("new", text, route = routes[0], more = routes.drop(1).map { it!! })
            return Understood("new", text, app)  // two requests, and not both are plain commands
        }
        route(text, now)?.let { return Understood("new", text, if (it.tool == "search_whatsapp") "whatsapp" else null, it) }
        if (ADD_BARE.matches(text))
            return Understood("new", text, route = Route(reply = "What should the task be? You can include when it's due.", pending = "add_task" to emptyMap()))
        MOVE_NAMED.matchEntire(text)?.let { m ->
            if (timeIn(m.groupValues[2]))
                return Understood("new", text, route = Route("update_task", mapOf("title" to m.groupValues[1], "when" to m.groupValues[2])), soft = true)
        }
        val isClaude = app == "claude" || app == "claude_code"
        if (isClaude) {
            val aboutSessions = DISCONNECT.matches(text) || CONNECT.matches(text) || START_WORK.matches(text) || SEARCH_SESSIONS.matches(text) ||
                (LIST_SESSIONS.containsMatchIn(text) && (ASKS_SERVICE.containsMatchIn(text) || WHICH.containsMatchIn(text) || again.isNotEmpty())) ||
                (app == "claude_code" && (again.isNotEmpty() || ASKS_SERVICE.containsMatchIn(text)))
            if (aboutSessions) return claude("new", text, again)
        }
        if (app in ON_WINDOWS && ASKS_SERVICE.containsMatchIn(text)) return service(text, app, again)
        if (app == null && paired && SCHOOL.containsMatchIn(text)) return service(text, null, again)
        if (app != null && !isClaude && (app == "whatsapp" || app in PLANNED) && ASKS_SERVICE.containsMatchIn(text))
            return Understood("new", text, app, Route(reply = explain(app, again)))
        val short = (text.split(SPACES).filter { it.isNotEmpty() }.size <= 4 && !QUESTION.containsMatchIn(text)) || IT_WORDS.containsMatchIn(text)
        val topic = if (app == null && TASK_WORDS.containsMatchIn(text)) "tasks" else null
        return Understood(if (state.topic != null && short && app == null) "follow_up" else "new", text, app, topic = topic)
    }
}

/** [paired]: whether there is a Windows computer to hand Claude Code requests to. */
fun understand(text: String, state: ConversationState, paired: Boolean, now: LocalDateTime = LocalDateTime.now()): Understood =
    Reading(state, paired, now).understand(text)

private fun stripLead(input: String): Pair<String, Boolean> {
    var text = input
    var marked = false
    while (true) {
        val m = LEAD.matchAt(text, 0) ?: break
        if (m.value.isEmpty()) break
        text = text.substring(m.value.length)
        marked = true
    }
    TAIL.find(text)?.let { text = text.substring(0, it.range.first); marked = true }
    return text.trim(' ', ',', '.') to marked
}

private fun timeIn(text: String): Boolean = try { strictWhen(parseRepeat(stripLead(text).first).second); true } catch (_: ToolError) { false }

/** Update the state from what was understood and what the tools really returned. */
fun settle(state: ConversationState, u: Understood, original: String, calls: List<Call>) {
    state.turn++
    val route = u.route
    state.pendingAction = route?.pending?.first
    state.pendingArguments = route?.pending?.second ?: emptyMap()
    if (u.kind == "clarification" && route?.reply?.startsWith("Do you mean") == true) {
        state.question = mapOf("app" to (u.app ?: ""), "text" to u.text, "heard" to (LOOSE_CLAUDE.find(u.text)?.value ?: ""))
        return
    }
    state.question = null

    var topic = u.app ?: u.topic
    for (call in calls) {
        if (!call.ok) continue
        state.lastToolResult = call.message.take(500)
        call.entity?.let { state.lastEntity = it; state.entityTurn = state.turn; topic = topic ?: TOPIC_OF_TOOL[it.kind] }
    }
    if (u.app == "claude_code" && (route?.tool == ASK_WINDOWS || route?.reply?.endsWith(NEEDS_WINDOWS) == true)) { state.lastEntity = Entity("claude", "", "Claude Code"); state.entityTurn = state.turn }
    if (topic == null && u.kind != "new") topic = state.topic
    if (topic != state.topic && calls.none { it.ok } && u.kind == "new" && state.entityTurn != state.turn) state.lastEntity = null  // the user has moved on
    state.topic = topic

    if (u.kind != "follow_up" && (u.app != null || route == null)) state.lastRequest = u.text
    u.app?.let { app ->
        val heard = findName(joinSpelling(original), app)?.heard?.lowercase()
        if (heard != null && heard != APP_BY_ID.getValue(app).label.lowercase()) state.corrections = state.corrections + (heard to app)
    }
}

/** Windows answered in this chat, so the phone's idea of "it" may be out of date. */
fun heardFromWindows(state: ConversationState, reply: String, aboutClaude: Boolean) {
    if (aboutClaude) {
        state.lastEntity = Entity("claude", "", "Claude Code"); state.entityTurn = state.turn; state.topic = "claude_code"
        state.pendingAction = null; state.question = null
    } else if (WINDOWS_ACTED.containsMatchIn(reply)) {
        state.lastEntity = null  // Windows knows what "it" is now, so a follow-up should go there
        state.pendingAction = null
    }
}

private val WINDOWS_ACTED = Regex("^(?:Added task|Updated task|Completed task|Deleted task|Reminder set|Reminder changed|Cancelled reminder):")
