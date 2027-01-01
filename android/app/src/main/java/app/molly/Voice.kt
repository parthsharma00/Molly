package app.molly

import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap

/**
 * Speech in and out. The microphone opens here only from [listen], after a tap, the assistant button or, when
 * hands-free is on, "Hey Molly", and closes when you stop talking. Speech is recognised on the phone unless you allow the online service.
 * Call these from the main thread. [whenFree] runs its argument once hands-free listening has let go of the microphone.
 */
class Voice(private val context: Context, private val store: Store, private val whenFree: (() -> Unit) -> Unit, private val onHeard: (String) -> Unit) {
    data class State(val listening: Boolean = false, val working: Boolean = false, val heard: String = "", val level: Float = 0f,
                     val speaking: Boolean = false, val problem: String = "")

    val state = MutableStateFlow(State())
    var silent: Boolean get() = store.meta("silent") == "1"; set(v) { store.setMeta("silent", if (v) "1" else "0"); if (v) hush() }
    var speak: String get() = store.meta("speak") ?: "voice"; set(v) = store.setMeta("speak", v)
    var online: Boolean get() = store.meta("online_speech") == "1"; set(v) = store.setMeta("online_speech", if (v) "1" else "0")

    private var recognizer: SpeechRecognizer? = null
    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var spoken = 0
    private val after = ConcurrentHashMap<String, (Boolean) -> Unit>()
    private val waiting = mutableListOf<Pair<String, (Boolean) -> Unit>>()
    val offlineAvailable get() = SpeechRecognizer.isOnDeviceRecognitionAvailable(context)

    fun listen() {
        hush()
        cancel()
        val recognizer = when {
            offlineAvailable -> SpeechRecognizer.createOnDeviceSpeechRecognizer(context)
            online && SpeechRecognizer.isRecognitionAvailable(context) -> SpeechRecognizer.createSpeechRecognizer(context)
            else -> {
                state.value = State(problem = "This phone has no offline speech recognition for Molly to use. Type instead, or allow the phone's online speech service in Settings.")
                return
            }
        }
        this.recognizer = recognizer
        val language = Locale.getDefault().takeIf { it.language == "en" }?.toLanguageTag() ?: "en-US"
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE, language).putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
            .putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, !online)
        recognizer.setRecognitionListener(object : RecognitionListener {
            override fun onReadyForSpeech(params: Bundle?) { state.value = State(listening = true) }
            override fun onBeginningOfSpeech() = Unit
            override fun onRmsChanged(db: Float) = state.update { it.copy(level = ((db + 2) / 12).coerceIn(0f, 1f)) }
            override fun onBufferReceived(buffer: ByteArray?) = Unit
            override fun onEndOfSpeech() = state.update { it.copy(listening = false, working = true, level = 0f) }
            override fun onPartialResults(results: Bundle) { best(results)?.let { text -> state.update { it.copy(heard = text) } } }
            override fun onEvent(type: Int, params: Bundle?) = Unit
            override fun onResults(results: Bundle) {
                val text = best(results)
                finish(if (text == null) "I didn't catch any words. Try again." else "", text.orEmpty())
                if (text != null) onHeard(text)
            }
            override fun onError(error: Int) {
                if (this@Voice.recognizer !== recognizer) return
                if (error in NO_LANGUAGE && Build.VERSION.SDK_INT >= 33) recognizer.triggerModelDownload(intent)
                finish(explain(error), "")
            }
        })
        state.value = State(listening = true)
        whenFree { if (this.recognizer === recognizer) recognizer.startListening(intent) }
    }

    private fun best(results: Bundle) = results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()?.trim()?.takeIf { it.isNotEmpty() }

    private fun finish(problem: String, heard: String) {
        recognizer?.destroy()
        recognizer = null
        state.value = State(problem = problem, heard = heard)
    }

    private fun explain(error: Int) = when (error) {
        SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> "I didn't catch any words. Try again."
        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "Molly needs permission to use the microphone."
        SpeechRecognizer.ERROR_AUDIO -> "The microphone isn't available. Another app may be using it."
        SpeechRecognizer.ERROR_NETWORK, SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> "The online speech service can't be reached. Type instead."
        in NO_LANGUAGE -> "The offline English speech pack isn't on this phone yet. Android has been asked to download it. Type for now."
        else -> "Speech recognition failed (code $error). Try again, or type instead."
    }

    /** Finish now and use what was heard. */
    fun done() { recognizer?.stopListening() }

    /** Throw away what was heard and close the microphone. */
    fun cancel() { recognizer?.let { recognizer = null; it.cancel(); it.destroy() }; state.update { State(speaking = it.speaking) } }

    // Speaking
    fun shouldSpeak(source: String) = !silent && (speak == "always" || (speak == "voice" && source == "voice"))

    /** Speaks, then calls [then] once: true if it was all spoken, false if it failed, was cut short or Molly is silent. */
    fun say(text: String, then: (Boolean) -> Unit = {}) {
        if (silent || text.isBlank()) return tell(then, false)
        state.update { it.copy(speaking = true) }  // from now, so hands-free doesn't listen to the start of it
        val engine = tts
        if (engine == null) {
            waiting += text to then
            tts = TextToSpeech(context) { status -> context.mainExecutor.execute { start(status) } }
        } else if (ttsReady) {
            val id = "molly${spoken++}"
            after[id] = then
            if (engine.speak(text.replace(Regex("[*#`]"), "").take(3500), TextToSpeech.QUEUE_ADD, null, id) != TextToSpeech.SUCCESS) ended(id, false)
        } else waiting += text to then
    }

    private fun start(status: Int) {
        val engine = tts ?: return
        if (status != TextToSpeech.SUCCESS) { tts = null; drop(); return }
        ttsReady = true
        // Prefer a voice that is stored on the phone, so replies aren't sent anywhere to be spoken.
        engine.voices?.filter { it.locale.language == "en" && !it.isNetworkConnectionRequired && "notInstalled" !in it.features }
            ?.maxByOrNull { it.quality * 10 + if (it.locale == Locale.getDefault()) 5 else 0 }?.let { engine.voice = it }
        engine.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(id: String?) = Unit
            override fun onDone(id: String?) = ended(id, true)
            override fun onStop(id: String?, interrupted: Boolean) = ended(id, false)
            @Deprecated("Deprecated in Java") override fun onError(id: String?) = ended(id, false)
        })
        waiting.toList().also { waiting.clear() }.forEach { (text, then) -> say(text, then) }
    }

    private fun tell(then: (Boolean) -> Unit, all: Boolean) = context.mainExecutor.execute { then(all) }

    private fun ended(id: String?, all: Boolean) {
        tell(after.remove(id ?: return) ?: return, all)
        if (after.isEmpty()) state.update { it.copy(speaking = false) }
    }

    private fun drop() {
        waiting.forEach { tell(it.second, false) }
        waiting.clear()
        state.update { it.copy(speaking = false) }
    }

    fun hush() { after.keys.forEach { ended(it, false) }; tts?.stop(); drop() }

    private companion object { val NO_LANGUAGE = setOf(SpeechRecognizer.ERROR_LANGUAGE_NOT_SUPPORTED, SpeechRecognizer.ERROR_LANGUAGE_UNAVAILABLE) }
}
