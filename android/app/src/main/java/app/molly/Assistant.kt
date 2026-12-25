package app.molly

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

/**
 * Decides where each request runs. Commands run here at once. Other questions go to Windows when it is
 * available, else to this phone's own model, else they wait for Windows, and the chat says which.
 */
class Assistant(private val store: Store, private val control: Control, private val actions: Actions, private val link: Link,
                private val llm: Llm, private val voice: Voice, private val main: CoroutineScope, private val afterChange: () -> Unit) {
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
        val route = route(text)
        if (route?.reply != null) return reply(chat, route.reply, source, token)
        if (route != null) return reply(chat, actions.run(route.tool!!, route.args, token, source).message, source, token)

        val windows = link.state.value
        val reachable = windows.online && !windows.paused && windows.model.isNotEmpty()
        if (windows.paired && (questions == "windows" || (questions == "auto" && reachable))) return askWindows(chat, messageId, text)
        if (questions != "windows" && llm.ready) try {
            return answerHere(chat, messageId, text, source, token, mayAct = true)
        } catch (e: NoModel) {
            if (!windows.paired || questions == "phone") return reply(chat, "${e.message} Commands such as \"add task\" still work.", source, token)
        }
        if (windows.paired && questions != "phone") return askWindows(chat, messageId, text)
        reply(chat, "That needs a language model, and there isn't one on this phone yet. You can download one in Settings, or pair " +
            "with Windows. Tasks, reminders, memory and search work without one. Type \"help\" to see them.", source, token)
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
        val source = store.get("message", job.text("message_id"))?.get("source") ?: "typed"
        work.launch {
            turn.withLock {
                try { answerHere(job.text("conversation_id"), job.text("message_id"), job.text("request"), source, token, mayAct = !handedOver) }
                catch (e: NoModel) { reply(job.text("conversation_id"), e.message!!, source, token) }
                finally { writing.value = null; afterChange() }
            }
        }
    }

    fun cancelJob(job: Row) { store.update("job", job.text("id"), "status" to "cancelled"); afterChange() }

    fun sendAgain(job: Row) {
        if (control.paused.value) return
        askWindows(job.text("conversation_id"), job.text("message_id"), job.text("request"))
        afterChange()
    }

    private suspend fun answerHere(chat: String, messageId: String, text: String, source: String, token: Control.Token, mayAct: Boolean) {
        writing.value = ""
        val earlier = store.messages(chat, 40).takeWhile { it["id"] != messageId }.takeLast(6).map { it.text("role") to it.text("text").take(600) }
            .dropWhile { it.first != "user" }
        val facts = store.memories().takeLast(20).joinToString("") { "\n- ${it["text"]}" }
        val now = LocalDateTime.now().format(DateTimeFormatter.ofPattern("EEEE, d MMMM yyyy, h:mm a", Locale.ENGLISH))
        fun system(canAct: Boolean) = "You are Molly, the user's personal assistant, running on their phone with no internet access. It is $now. " +
            "Reply in plain, friendly, short sentences. " +
            (if (canAct) "To add a task, set a reminder, finish a task or remember a fact, call the matching tool. Never say something is saved, set or done unless a tool confirmed it. "
            else "You can only talk: you can't save, change or remember anything. If asked to, say to type a command such as \"add task buy milk\" or \"remind me to call mum at 7pm\". ") +
            "You cannot see live information, send messages or open files. For other questions, answer from your own knowledge." +
            if (facts.isNotEmpty()) "\nFacts the user asked you to remember:$facts" else ""
        var done = ""
        val answer = llm.chat(::system, earlier, text, if (mayAct) actions.forModel else emptyList(),
            { name, args -> actions.run(name, args, token, source).also { done = it.message } }) { if (!token.cancelled) writing.value = it }
        token.check()
        val claim = if (!answer.acted && CLAIM.containsMatchIn(answer.text.take(160).replace('\u2019', '\''))) "\n\nI haven't actually saved or changed anything, though. Try a command such as \"add task\"." else ""
        reply(chat, answer.text.ifEmpty { done.ifEmpty { "I don't have an answer for that." } } + claim, source, token)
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
        work.coroutineContext.cancelChildren()
        main.launch { voice.hush(); voice.cancel() }
    }

    /** Halt everything until Resume, including questions Windows hasn't finished. */
    fun pause() {
        control.pause()
        work.coroutineContext.cancelChildren()
        main.launch { voice.hush(); voice.cancel() }
        store.jobs().filter { it["status"] == "waiting" || it["status"] == "running" }.forEach { store.update("job", it.text("id"), "status" to "cancelled") }
        afterChange()
    }

    fun resume() { control.resume(); afterChange() }

    private companion object {
        // As in molly/assistant.py: small models sometimes say they did something without doing it.
        const val DID = "(?:set|added|saved|noted|marked|recorded|created|scheduled|updated|completed|cancell?ed|deleted|removed|made a note)"
        val CLAIM = Regex("\\bI(?:'ve| have)?(?: now| also| just)? $DID\\b|\\bI(?:'ll| will)(?: now| also)? (?:set|add|save|note|remind|remember|track)\\b|\\b(?:is|been|are) (?:now )?$DID\\b", RegexOption.IGNORE_CASE)
    }
}
