package app.molly

import android.app.ActivityManager
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Debug
import com.google.ai.edge.litertlm.Backend
import com.google.ai.edge.litertlm.Content
import com.google.ai.edge.litertlm.Contents
import com.google.ai.edge.litertlm.ConversationConfig
import com.google.ai.edge.litertlm.Engine
import com.google.ai.edge.litertlm.EngineConfig
import com.google.ai.edge.litertlm.Message
import com.google.ai.edge.litertlm.OpenApiTool
import com.google.ai.edge.litertlm.SamplerConfig
import com.google.ai.edge.litertlm.ToolCall
import com.google.ai.edge.litertlm.tool
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

data class Model(val id: String, val name: String, val note: String, val file: String, val url: String, val sha256: String,
                 val megabytes: Int, val needsFreeMb: Int, val usesTools: Boolean = true)

private const val HF = "https://huggingface.co/litert-community"
private const val CORRECTION = "You just told the user something was saved, changed or will be remembered, but you called no tool, so " +
    "nothing happened. Call the right tool now. If no tool fits, tell the user plainly that nothing was saved."
val MODELS = listOf(
    Model("gemma-4-e2b", "Gemma 4 E2B", "Best answers on a phone. Needs a lot of memory", "gemma-4-E2B-it.litertlm",
        "$HF/gemma-4-E2B-it-litert-lm/resolve/main/gemma-4-E2B-it.litertlm", "3bbd6af6e175fec302cf1a0ebbbf13a0dd15a446215e20abec980042d9f27415", 2482, 2000),
    Model("qwen3-1.7b", "Qwen3 1.7B", "Slower than Gemma and less reliable", "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm",
        "$HF/Qwen3-1.7B/resolve/main/Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm", "2a72330b504a6596d53a2c00923c57173b10f1b83e6a541213ffec08d1fc5de8", 977, 1300),
    Model("qwen3-0.6b", "Qwen3 0.6B", "Small and light. Chat only: it can't add tasks, and it makes more mistakes", "Qwen3-0.6B.litertlm",
        "$HF/Qwen3-0.6B/resolve/main/Qwen3-0.6B.litertlm", "c5f39b4191926786c3e6668b62af4d6eb15248dfc7a5348252a9b406f33f2108", 614, 800, usesTools = false))

/** No model could answer, explained for the user. */
class NoModel(message: String) : Exception(message)

/** Small language models that run on the phone itself with LiteRT-LM. Nothing is downloaded until asked. */
class Llm(private val context: Context, private val store: Store, private val scope: CoroutineScope) {
    data class Download(val id: String, val done: Long, val total: Long, val problem: String = "")

    val download = MutableStateFlow<Download?>(null)
    val changed = MutableStateFlow(0)
    private var downloading: Job? = null
    private val folder = File(context.filesDir, "models").apply { mkdirs() }
    private val lock = Mutex()
    private var engine: Engine? = null
    private var loaded = ""
    private var unload: Job? = null

    private val own get() = store.meta("own_model")?.let { Model("own", it, "Your own file", "own.litertlm", "", "", (File(folder, "own.litertlm").length() / 1_000_000).toInt(), 800) }
    val models: List<Model> get() = MODELS + listOfNotNull(own)
    fun installed(model: Model) = File(folder, model.file).exists()
    var main: String get() = store.meta("main_model") ?: "gemma-4-e2b"; set(v) { store.setMeta("main_model", v); changed.update { it + 1 } }
    var light: String get() = store.meta("light_model") ?: "qwen3-0.6b"; set(v) { store.setMeta("light_model", v); changed.update { it + 1 } }
    var gpu: Boolean get() = store.meta("gpu") == "1"; set(v) { store.setMeta("gpu", if (v) "1" else "0"); changed.update { it + 1 } }

    /** The main model, then the light one, then any other that is installed. */
    private fun candidates() = listOf(main, light).mapNotNull { id -> models.find { it.id == id } }.plus(models).distinct().filter(::installed)
    val ready get() = candidates().isNotEmpty()

    // Files
    fun startDownload(model: Model) {
        if (downloading?.isActive == true) return
        download.value = Download(model.id, 0, model.megabytes * 1_000_000L)
        downloading = scope.launch(Dispatchers.IO) {
            val part = File(folder, model.file + ".part")
            try {
                if (folder.usableSpace < model.megabytes * 1_100_000L) throw IOException("There isn't enough free space for this model.")
                fetch(model, part)
                val seen = MessageDigest.getInstance("SHA-256").let { digest ->
                    part.inputStream().use { input ->
                        val buffer = ByteArray(1 shl 20)
                        while (true) { ensureActive(); val n = input.read(buffer); if (n < 0) break; digest.update(buffer, 0, n) }
                    }
                    digest.digest().joinToString("") { "%02x".format(it) }
                }
                if (seen != model.sha256) { part.delete(); throw IOException("The download was damaged or has changed, so it was discarded.") }
                part.renameTo(File(folder, model.file))
                store.log("control", "Downloaded the model ${model.name}")
                download.value = null
            } catch (e: CancellationException) {
                download.value = null
                throw e
            } catch (e: IOException) {
                download.value = Download(model.id, part.length(), model.megabytes * 1_000_000L, e.message?.takeIf { it.endsWith(".") } ?: "The download stopped. Check the internet connection, then try again to continue.")
            } finally { changed.update { it + 1 } }
        }
    }

    private suspend fun fetch(model: Model, part: File) = withContext(Dispatchers.IO) {
        val have = part.length()
        val connection = URL(model.url).openConnection() as HttpURLConnection
        connection.connectTimeout = 15_000
        connection.readTimeout = 30_000
        if (have > 0) connection.setRequestProperty("Range", "bytes=$have-")
        try {
            val code = connection.responseCode
            if (code == 416) return@withContext
            if (code !in 200..299) throw IOException("The download site refused ($code).")
            RandomAccessFile(part, "rw").use { out ->
                var at = if (code == 206) have else 0L
                out.setLength(at)
                out.seek(at)
                val total = at + connection.contentLengthLong
                connection.inputStream.use { input ->
                    val buffer = ByteArray(1 shl 18)
                    while (true) {
                        ensureActive()
                        val n = input.read(buffer)
                        if (n < 0) break
                        out.write(buffer, 0, n)
                        at += n
                        download.value = Download(model.id, at, total)
                    }
                }
            }
        } finally { connection.disconnect() }
    }

    fun cancelDownload() { downloading?.cancel(); download.value = null }

    suspend fun importFile(uri: Uri, name: String) = withContext(Dispatchers.IO) {
        val part = File(folder, "own.part")
        context.contentResolver.openInputStream(uri)!!.use { input -> part.outputStream().use { input.copyTo(it, 1 shl 20) } }
        release()
        part.renameTo(File(folder, "own.litertlm"))
        store.setMeta("own_model", name)
        main = "own"
    }

    suspend fun remove(model: Model) {
        release()
        File(folder, model.file).delete()
        File(folder, model.file + ".part").delete()
        if (model.id == "own") store.removeMeta("own_model")
        changed.update { it + 1 }
    }

    // Running
    private fun freeMb() = ActivityManager.MemoryInfo().also { context.getSystemService(ActivityManager::class.java).getMemoryInfo(it) }.availMem / 1_000_000

    private fun load(model: Model): Engine {
        if (loaded == model.id + gpu) engine?.let { return it }
        closeEngine()
        fun start(backend: Backend) = Engine(EngineConfig(modelPath = File(folder, model.file).path, backend = backend,
            maxNumTokens = 4096, cacheDir = context.cacheDir.path)).also { try { it.initialize() } catch (e: Exception) { it.close(); throw e } }
        engine = if (gpu) try { start(Backend.GPU()) } catch (_: Exception) { start(Backend.CPU()) } else start(Backend.CPU())
        loaded = model.id + gpu
        return engine!!
    }

    private fun closeEngine() { engine?.close(); engine = null; loaded = "" }
    suspend fun release() = lock.withLock { withContext(Dispatchers.IO) { closeEngine() } }

    /** Gives the memory back when Android asks, unless an answer is being written. */
    fun releaseIfIdle() { if (lock.tryLock()) try { closeEngine() } finally { lock.unlock() } }

    /** [toolWords]: the reply is the tools' own words about what they did. */
    data class Reply(val text: String, val model: String, val toolWords: Boolean = false)

    /**
     * Cancelling the coroutine stops the model. [act] runs a tool; with no [tools] the model can only talk. A reply
     * that claims something [untrue] is sent back once. When [mayFinish], a tool's words about an action are the answer.
     */
    suspend fun chat(system: (canAct: Boolean) -> String, history: List<Pair<String, String>>, question: String, tools: List<Tool>,
                     act: (String, Map<String, String?>) -> Actions.Result, untrue: (String) -> Boolean, mayFinish: Boolean,
                     onText: (String) -> Unit): Reply = lock.withLock {
        unload?.cancel()
        val problems = mutableListOf<String>()
        for (model in candidates()) {
            if (loaded != model.id + gpu && freeMb() < model.needsFreeMb) { problems += "${model.name} needs more free memory"; continue }
            val ready = try { withContext(Dispatchers.IO) { load(model) } } catch (e: CancellationException) { throw e } catch (e: Exception) {
                android.util.Log.w("Molly", "Could not load ${model.name}", e)
                problems += "${model.name} did not start"
                continue
            }
            val offered = if (model.usesTools) tools else emptyList()
            try { return@withLock converse(ready, model, system(offered.isNotEmpty()), history, question, offered, act, untrue, mayFinish, onText) }
            finally { unload = scope.launch { delay(3 * 60_000); release() } }
        }
        throw NoModel(if (problems.isEmpty()) "No language model is installed on this phone." else problems.joinToString(". ") + ".")
    }

    private suspend fun converse(engine: Engine, model: Model, system: String, history: List<Pair<String, String>>, question: String,
                                 tools: List<Tool>, act: (String, Map<String, String?>) -> Actions.Result, untrue: (String) -> Boolean,
                                 mayFinish: Boolean, onText: (String) -> Unit): Reply {
        val conversation = engine.createConversation(ConversationConfig(
            systemInstruction = Contents.of(system),
            initialMessages = history.map { (role, text) -> if (role == "user") Message.user(text) else Message.model(text) },
            samplerConfig = SamplerConfig(topK = 40, topP = 0.95, temperature = 0.6),
            tools = tools.map { t -> tool(object : OpenApiTool {
                override fun getToolDescriptionJsonString() = t.schema()
                override fun execute(paramsJsonString: String) = "{}"  // never called: tools run through act() below
            }) },
            automaticToolCalling = false))
        val shown = StringBuilder()
        var acted = false
        var corrected = false
        try {
            var message = Message.user(question)
            repeat(5) { round ->
                val calls = mutableListOf<ToolCall>()
                conversation.sendMessageStream(message, extraContext = mapOf("enable_thinking" to false)).collect {
                    calls += it.toolCalls
                    words(it).let { new -> if (new.isNotEmpty()) { shown.append(new); onText(visible(shown)) } }
                }
                if (round == 4) return Reply(visible(shown), model.name)
                if (calls.isEmpty()) {
                    // Sent back once, and never after it has acted: an action is not repeated to fix a sentence.
                    if (corrected || acted || tools.isEmpty() || !untrue(visible(shown))) return Reply(visible(shown), model.name)
                    corrected = true
                    shown.clear()
                    onText("")
                    message = Message.user(CORRECTION)
                    return@repeat
                }
                val results = calls.map { call -> act(call.name, call.arguments.mapValues { it.value?.toString() }) }
                acted = acted || results.any { it.ok }
                if (mayFinish && results.all { it.ok && it.direct }) {
                    val said = listOf(visible(shown), results.joinToString("\n") { it.message }).filter { it.isNotEmpty() }.joinToString("\n\n")
                    onText(said)
                    return Reply(said, model.name, toolWords = true)
                }
                if (shown.isNotEmpty()) shown.append("\n\n")
                message = Message.tool(Contents.of(calls.zip(results).map { (call, result) ->
                    Content.ToolResponse(call.name, JSONObject().put("result", result.message).toString())
                }))
            }
            return Reply(visible(shown), model.name)
        } finally {
            conversation.cancelProcess()
            conversation.close()
        }
    }

    private fun words(message: Message) = message.contents.contents.filterIsInstance<Content.Text>().joinToString("") { it.text }

    private fun visible(text: CharSequence) = text.replace(Regex("<think>.*?(</think>|$)", RegexOption.DOT_MATCHES_ALL), "").trim()

    /** Times one model on this device. The result names the device, so emulator figures can't pass for phone ones. */
    suspend fun measure(model: Model): String {
        release()
        return lock.withLock {
            val free = freeMb()
            val start = System.nanoTime()
            fun since() = (System.nanoTime() - start) / 1e9
            val engine = withContext(Dispatchers.IO) { load(model) }
            val loadedAt = since()
            var first = 0.0
            var pieces = 0
            val conversation = engine.createConversation(ConversationConfig(systemInstruction = Contents.of("You are a helpful assistant.")))
            try {
                conversation.sendMessageStream("Explain in about 100 words why the sky is blue.", extraContext = mapOf("enable_thinking" to false)).collect {
                    if (words(it).isNotEmpty()) { if (pieces++ == 0) first = since() }
                }
            } finally { conversation.cancelProcess(); conversation.close() }
            val end = since()
            val memory = Debug.MemoryInfo().also { Debug.getMemoryInfo(it) }.totalPss / 1000
            "%s on %s%s, %s\nLoaded in %.1f s. First words %.1f s later. Then %.1f tokens a second (%d).\nMolly used %d MB. %d MB was free before.".format(
                model.name, "${Build.MANUFACTURER} ${Build.MODEL}", if (isEmulator) " (EMULATOR, not a real phone)" else "", if (gpu) "graphics chip" else "processor",
                loadedAt, first - loadedAt, (pieces - 1) / (end - first).coerceAtLeast(0.01), pieces, memory, free)
        }.also { store.setMeta("speed_test", it) }
    }
}

val isEmulator = Build.HARDWARE in setOf("ranchu", "goldfish") || Build.FINGERPRINT.contains("generic") || Build.PRODUCT.startsWith("sdk")
