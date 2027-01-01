package app.molly

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

/**
 * Decides where each request runs. Commands run here at once. Other questions go to Windows when it is
 * available, else to this phone's own model, else they wait for Windows, and the chat says which.
 */
class Assistant(private val store: Store, private val control: Control, private val actions: Actions, private val link: Link,
                private val llm: Llm, private val voice: Voice, private val media: Media, private val main: CoroutineScope,
                private val leaveCall: () -> Unit, private val afterChange: () -> Unit) {
    /** The reply being written on this phone, or null. */
    val writing = MutableStateFlow<String?>(null)
    val conversation = MutableStateFlow(store.latestConversation() ?: newId())
    var questions: String get() = store.meta("questions") ?: "auto"; set(v) = store.setMeta("questions", v)  // auto | phone | windows

    private val work = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val turn = Mutex()

    private fun newId() = store.create("conversation").text("id")
    fun newChat() { if (store.messages(conversation.value, 1).isNotEmpty()) conversation.value = newId() }

    /** False, doing nothing, while paused. */
    fun submit(raw: String, source: String): Boolean {
        val text = raw.trim()
        if (text.isEmpty()) return false
        if (isStop(text)) { pause(); return true }
        if (isResume(text)) { resume(); return true }
        if (control.paused.value) return false
        val token = control.token()
        val chat = conversation.value
        val message = save(chat, "user", text, source)
        if (store.get("conversation", chat)!!.text("title").isEmpty())
            store.update("conversation", chat, "title" to text.split(Regex("\\s+")).joinToString(" ").take(60))
        work.launch {
            turn.withLock {
                try { handle(chat, message.text("id"), text, source, token) } catch (e: CancellationException) { throw e } catch (e: Exception) {
                    android.util.Log.e("Molly", "Request failed", e)
                    store.log("error", "Request failed: ${e.message}", text, "error")
                    reply(chat, "Something went wrong: ${e.message}", source, token)
                } finally { writing.value = null; afterChange() }
            }
        }
        return true
    }

    private suspend fun handle(chat: String, messageId: String, text: String, source: String, token: Control.Token) {
        if (music(chat, text, source, token)) return
        val state = stateOf(chat, messageId)
        val u = understand(text, state, link.state.value.paired)
        val calls = mutableListOf<Call>()
        try {
            val route = u.route
            if (route?.reply != null) return reply(chat, route.reply, source, token)
            if (route?.tool == ASK_WINDOWS) {
                store.setMeta("claude:$messageId", if (u.app == "claude_code") "1" else "service")  // only Windows can answer this one
                askWindows(chat, messageId, u.text)
                if (!link.state.value.online) speak("I can't reach Windows, so that is waiting for it.", source)
                return
            }
            if (route != null) {
                val result = act(calls, route.tool!!, route.args, token, source)
                var message = result.message
                if (result.ok) for (next in u.more) message += "\n" + act(calls, next.tool!!, next.args, token, source).message  // "add milk and remind me to call Sam"
                if (result.ok || !u.soft) return reply(chat, message, source, token)
                calls.clear()
            }
            ask(chat, messageId, text, u, state, calls, source, token)
        } finally {
            settle(state, u, text, calls)
            store.setMeta("state:$chat", state.dump())
            store.setMeta("turn:$messageId", JSONObject().put("topic", state.topic).put("resolved", u.text).toString())
        }
    }

    /**
     * Music on this phone, unless [text] may answer something Molly asked. Not one of the [actions], because those go in the
     * activity list with their result. Stop ends the wait for the result, and then nothing is said.
     */
    private suspend fun music(chat: String, text: String, source: String, token: Control.Token): Boolean {
        val asked = ConversationState.load(store.meta("state:$chat"))
        if (asked.pendingAction != null || asked.question != null) return false
        val speaking = voice.state.value.speaking  // Android may count her voice as music
        val command = mediaCommand(text, !speaking && media.playing) ?: return false
        if (speaking) { withContext(Dispatchers.Main) { voice.hush() }; delay(300) }
        token.check()
        reply(chat, runInterruptible(Dispatchers.IO) { media.run(command) }, source, token)
        return true
    }

    /** What the conversation is about, kept on this phone only, so a restart changes nothing. */
    private fun stateOf(chat: String, before: String): ConversationState {
        val state = ConversationState.load(store.meta("state:$chat"))
        val messages = store.messages(chat, 40).takeWhile { it["id"] != before }
        val last = messages.indexOfLast { it["role"] == "assistant" }
        val reply = messages.getOrNull(last)
        if (reply != null && reply["device_id"] != store.deviceId && store.meta("heard:$chat") != reply["id"]) {
            val asked = messages.take(last).lastOrNull { it["role"] == "user" }
            heardFromWindows(state, reply.text("text"), reply["source"] == "claude" || asked != null && store.meta("claude:${asked["id"]}") == "1")
            store.setMeta("heard:$chat", reply.text("id"))
        }
        return state
    }

    private fun act(calls: MutableList<Call>, name: String, args: Map<String, String?>, token: Control.Token, source: String) =
        actions.run(name, args, token, source).also { calls.add(Call(name, args, it.ok, it.message, it.entity)) }

    /** A question for a language model: Windows' when it is there, else this phone's, else it waits. */
    private suspend fun ask(chat: String, messageId: String, text: String, u: Understood, state: ConversationState,
                            calls: MutableList<Call>, source: String, token: Control.Token) {
        // Windows reads the message itself, except where the phone has had to put it right.
        val forWindows = if (u.kind == "clarification" || u.kind == "correction") u.text else text
        val windows = link.state.value
        val reachable = windows.online && !windows.paused && windows.model.isNotEmpty()
        if (windows.paired && (questions == "windows" || (questions == "auto" && reachable))) return askWindows(chat, messageId, forWindows)
        if (questions != "windows" && llm.ready) try {
            return answerHere(chat, messageId, text, u.text, note(u, state), calls, source, token, mayAct = true)
        } catch (e: NoModel) {
            if (!windows.paired || questions == "phone") return reply(chat, "${e.message} Commands such as \"add task\" still work.", source, token)
        }
        if (windows.paired && questions != "phone") return askWindows(chat, messageId, forWindows)
        reply(chat, "That needs a language model, and there isn't one on this phone yet. You can download one in Settings, or pair " +
            "with Windows. Tasks, reminders, memory and search work without one. Type \"help\" to see them.", source, token)
    }

    /** What Molly has worked out about this message, for the model. */
    private fun note(u: Understood, state: ConversationState): String {
        val facts = mutableListOf<String>()
        if (u.app != null && u.app != "email") facts.add("The user is talking about ${APP_BY_ID.getValue(u.app).label}.")
        if (u.kind == "correction") facts.add("They are correcting how something was heard. Answer the corrected request.")
        state.entity?.takeIf { u.kind != "new" && it.kind != "claude" }?.let { facts.add("\"It\" most likely means the ${it.kind} \"${it.title}\".") }
        return facts.joinToString(" ")
    }

    /** Leaves the question for Windows. Windows claims it before starting, so it runs at most once. */
    private fun askWindows(chat: String, messageId: String, text: String) {
        store.create("job", "request" to text, "conversation_id" to chat, "message_id" to messageId)
        link.kick()
    }

    /** Answer a question on the phone after all. Windows may already have it, so then nothing is changed twice. */
    fun answerHere(job: Row) {
        if (control.paused.value) return
        val handedOver = store.delivered(job.text("id"))
        store.update("job", job.text("id"), "status" to "cancelled")
        val token = control.token()
        val chat = job.text("conversation_id")
        val messageId = job.text("message_id")
        val source = store.get("message", messageId)?.get("source") ?: "typed"
        work.launch {
            turn.withLock {
                val calls = mutableListOf<Call>()
                try { answerHere(chat, messageId, job.text("request"), job.text("request"), "", calls, source, token, mayAct = !handedOver) }
                catch (e: NoModel) { reply(chat, e.message!!, source, token) }
                finally {
                    calls.lastOrNull { it.ok && it.entity != null }?.let {
                        val state = ConversationState.load(store.meta("state:$chat"))
                        state.lastEntity = it.entity
                        state.entityTurn = state.turn
                        store.setMeta("state:$chat", state.dump())
                    }
                    writing.value = null; afterChange()
                }
            }
        }
    }

    /** The open tasks and reminders, which the model is always told about. */
    private fun agenda(): String {
        val tasks = store.tasks()
        val reminders = store.reminders()
        val lines = mutableListOf(if (tasks.isEmpty()) "They have no open tasks."
            else "Open tasks${if (tasks.size > AGENDA) " ($AGENDA of ${tasks.size}, soonest first)" else ""}:")
        tasks.take(AGENDA).forEach { lines.add("- ${describeTask(it)}") }
        if (reminders.isNotEmpty()) { lines.add("Reminders:"); reminders.take(AGENDA).forEach { lines.add("- ${describeReminder(it)}") } }
        return lines.joinToString("\n")
    }

    /** True for a request only Windows can answer, so the phone doesn't offer to. */
    fun needsWindows(messageId: String) = store.meta("claude:$messageId") != null

    fun cancelJob(job: Row) { store.update("job", job.text("id"), "status" to "cancelled"); afterChange() }

    fun sendAgain(job: Row) {
        if (control.paused.value) return
        askWindows(job.text("conversation_id"), job.text("message_id"), job.text("request"))
        afterChange()
    }

    /** [said] is what the user typed or spoke, and [question] is what Molly understood by it. */
    private suspend fun answerHere(chat: String, messageId: String, said: String, question: String, note: String,
                                   calls: MutableList<Call>, source: String, token: Control.Token, mayAct: Boolean) {
        writing.value = ""
        var hidden = false
        val earlier = store.messages(chat, 40).takeWhile { it["id"] != messageId }.map { m ->
            val role = m.text("role")
            if (role == "user") hidden = store.meta("claude:${m["id"]}") != null
            val text = when {
                role == "user" -> store.meta("turn:${m["id"]}")?.let { JSONObject(it).getString("resolved") } ?: m.text("text")
                // What Windows said about sessions, school or ads stays out of unrelated requests.
                hidden || m["source"] == "claude" || m["source"] == "briefing" -> "(An answer from their Windows computer.)"
                else -> m.text("text")
            }
            role to text.take(600)
        }.takeLast(6).dropWhile { it.first != "user" }
        val facts = store.memories().takeLast(20).joinToString("") { "\n- ${it["text"]}" }
        val now = LocalDateTime.now().format(DateTimeFormatter.ofPattern("EEEE, d MMMM yyyy, h:mm a", Locale.ENGLISH))
        val agenda = agenda()
        fun system(canAct: Boolean) = "You are Molly, the user's personal assistant, running on their phone with no internet access. It is $now. " +
            "Reply in plain, friendly, short sentences. " +
            (if (canAct) "To add, change or finish a task, set or move a reminder, or remember a fact, call the matching tool. To correct or move a task, use update_task. " +
                "Never say something is saved, set or done unless a tool confirmed it. "
            else "You can only talk: you can't save, change or remember anything. If asked to, say to type a command such as \"add task buy milk\" or \"remind me to call mum at 7pm\". ") +
            "Answer questions about their tasks and reminders from the lists below, which are up to date. " +
            "You cannot see live information, send messages or open files. For other questions, answer from your own knowledge." +
            "\n\n$agenda" +
            (if (facts.isNotEmpty()) "\nFacts the user asked you to remember:$facts" else "") +
            (if (note.isNotEmpty()) "\n$note" else "")

        // A model only gets the tools that remove things when the user's own words ask for that.
        val mayRemove = REMOVE.containsMatchIn(said)
        val offered = if (!mayAct) emptyList() else actions.forModel + if (mayRemove) REMOVERS.mapNotNull(actions.tools::get) else emptyList()
        fun done() = calls.filter { it.ok && actions.tools[it.name]?.readOnly == false }.map { it.name }.toSet()
        val answer = llm.chat(::system, earlier, question, offered, { name, args ->
            val tool = offered.find { it.name == name }
            // Recorded as a failed call, so the history shows what was tried.
            fun refuse(why: String) = Actions.Result(false, why).also { calls.add(Call(name, args, false, why)) }
            if (name in REMOVERS && !mayRemove) refuse("Not done, because the user did not ask to remove anything. If they have finished or already got it, " +
                "use complete_task. If they are correcting or moving it, use update_task or update_reminder.")
            else if (tool == null) refuse("There is no tool called $name.")
            else try {
                val checked = args["when"]?.let { args + ("when" to usersTime(it, question)) } ?: args
                if (!tool.readOnly && calls.any { it.ok && it.name == name && it.args == checked }) Actions.Result(true, "Already done in this turn. Do not repeat it.")
                else act(calls, name, checked, token, source)
            } catch (e: ToolError) { refuse(e.message!!) }
        }, untrue = { claimsAction(it, done()) }, mayFinish = !MORE_TO_DO.containsMatchIn(question)) { if (!token.cancelled) writing.value = it }
        token.check()
        var text = answer.text.ifEmpty { calls.filter { it.ok }.joinToString("\n") { it.message }.ifEmpty { "I don't have an answer for that." } }
        if (!answer.toolWords && claimsAction(answer.text, done()))
            text += if (done().isNotEmpty()) "\n\nTo be clear, I haven't actually done that."
            else "\n\nI haven't actually saved or changed anything, though. Try asking again in different words."
        reply(chat, text, source, token)
    }

    private fun save(chat: String, role: String, text: String, source: String) =
        store.create("message", "conversation_id" to chat, "role" to role, "text" to text, "source" to source)

    private fun reply(chat: String, text: String, source: String, token: Control.Token) {
        token.check()
        save(chat, "assistant", text, "molly")
        speak(text, source)
    }

    fun speak(text: String, source: String) { if (voice.shouldSpeak(source)) main.launch { voice.say(text) } }

    // Stopping
    /** End this answer. New requests still work. */
    fun interrupt() {
        control.interrupt()
        leaveCall()
        work.coroutineContext.cancelChildren()
        main.launch { voice.hush(); voice.cancel() }
    }

    /** Halt everything until Resume, including questions Windows hasn't finished. */
    fun pause() {
        control.pause()
        leaveCall()
        work.coroutineContext.cancelChildren()
        main.launch { voice.hush(); voice.cancel() }
        store.jobs().filter { it["status"] == "waiting" || it["status"] == "running" }.forEach { store.update("job", it.text("id"), "status" to "cancelled") }
        afterChange()
    }

    fun resume() { control.resume(); afterChange() }
}

// As in molly/assistant.py: small models sometimes say they did something without calling a tool. Only the
// opening of a reply is checked, so drafts and essays written in the first person are left alone.
private const val DID = "(?:set|added|saved|noted|marked|recorded|created|scheduled|updated|completed|cancell?ed|deleted|removed|made a note)"
private const val WILL = "(?:set|add|save|note|mark|remind|remember|track|keep track|keep (?:that|this|it) in mind|nudge|ping|cancel|delete|remove|make (?:a note|sure))"
private fun rx(pattern: String) = Regex(pattern, RegexOption.IGNORE_CASE)
private val CLAIM = rx("\\bI(?:'ve| have)?(?: now| also| just)? $DID\\b|\\bI(?:'ll| will)(?: now| also)? $WILL\\b|\\b(?:is|been|are) (?:now )?$DID\\b")
// A model that has seen "Added task: X" in the conversation may just write it, instead of doing it.
private val ECHO = rx("^\\W*(?:(?:added|updated|completed|deleted|removed|cancell?ed|changed|moved|renamed|saved|marked|created|finished)" +
    "(?: the| your| a| an)? (?:task|reminder|to-?do|memory|fact)s?\\b|(?:task|reminder)s? (?:added|updated|completed|deleted|removed|set|changed|cancell?ed|created)\\b|forgotten:)")
private const val AGENDA = 12  // tasks and reminders the model is always told about
// Claims only particular tools can make true. The phone has none of them.
private val OUTSIDE = rx("\\bI(?:'ve| have)? (?:now |also |just )?(?:sent|emailed|messaged|posted|submitted|booked|paid|called|uploaded)\\b" +
    "|\\b(?:has|have) been (?:sent|submitted|posted|booked|paid|uploaded)\\b")
private val SESSION = rx("\\bI(?:'ve| have)? (?:now |also |just )?(?:started|launched|opened|kicked off|asked Claude|told Claude)\\b" +
    "|\\bsession (?:is|has been|was) (?:now )?(?:started|launched|running)\\b")
private val ENDS_SESSION = setOf("start_claude_work", "continue_claude_work", "review_claude_work", "claude_work_status", "list_claude_sessions", "show_claude_session")

/** True if the reply opens by claiming something that no tool in [done] did. */
fun claimsAction(text: String, done: Set<String> = emptySet()): Boolean {
    val opening = text.trim().take(160).replace('\u2019', '\'')
    if (OUTSIDE.containsMatchIn(opening) || SESSION.containsMatchIn(opening) && done.none { it in ENDS_SESSION }) return true
    return done.isEmpty() && (CLAIM.containsMatchIn(opening) || ECHO.containsMatchIn(opening))
}

// Small models sometimes delete something the user only wanted to change.
val REMOVE = rx("\\b(?:delet\\w*|remov\\w*|cancel\\w*|drop|scrap|clear|erase|bin|get rid|take .+ off|forget|never ?mind|no longer|don'?t (?:need|want)|not needed|stop)\\b")
val REMOVERS = setOf("delete_task", "cancel_reminder", "forget")
private val MORE_TO_DO = rx("\\b(?:and|then|also|after that|plus)\\b|\\?")  // the request may have a second part
