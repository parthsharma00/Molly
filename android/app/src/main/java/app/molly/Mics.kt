package app.molly

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.SystemClock
import java.io.Closeable
import java.io.IOException
import kotlin.math.log10
import kotlin.math.sqrt

const val RATE = 16_000

/** An open microphone. */
interface Sound : Closeable {
    /** What Android says it is really recording from. */
    val name: String
    /** Another app has the microphone, so Android gives Molly silence. */
    val silenced: Boolean
    /** The next tenth of a second. */
    fun read(): FloatArray
}

interface Microphones {
    /** The microphone to use now, and why it isn't the chosen one. [own]: any sound playing may be Molly's voice, not music. */
    fun pick(own: Boolean): Pair<Mics.Mic, String>
    /** True while a phone or internet call has the sound, when Molly must keep out. A phone that is only ringing doesn't count. */
    val inCall: Boolean
    fun open(mic: Mics.Mic): Sound
}

/**
 * Which microphone hands-free listening uses. Android records from one at a time. A Bluetooth headset's microphone
 * only works in call mode, which makes music on that headset stop or sound like a phone call.
 */
class Mics(context: Context, private val store: Store) : Microphones {
    private val audio = context.getSystemService(AudioManager::class.java)

    data class Mic(val key: String, val name: String, val headset: Boolean)

    /** auto: the headset when one is connected and no music is playing, otherwise the phone. Or the key of one of [all]. */
    var chosen: String get() = store.meta("mic") ?: "auto"; set(v) = store.setMeta("mic", v)

    fun all(): List<Mic> = (audio.getDevices(AudioManager.GET_DEVICES_INPUTS).filter { it.type in PLUGGED } + headsets()).map(::describe).distinctBy { it.key }
        .let { listOf(PHONE) + it }

    private fun headsets() = audio.availableCommunicationDevices.filter { it.type in WIRELESS }
    private fun describe(d: AudioDeviceInfo) = when (d.type) {
        AudioDeviceInfo.TYPE_BUILTIN_MIC -> PHONE
        AudioDeviceInfo.TYPE_WIRED_HEADSET -> Mic("wire:Wired headset", "Wired headset", false)  // Android gives it the phone's own name
        else -> Mic("${if (d.type in WIRELESS) "bt" else "wire"}:${d.productName}", "${d.productName}", d.type in WIRELESS)
    }

    private var played: Long? = null
    private var music = false
    /** Counts for ten seconds after it stops, so the gap between two songs doesn't put a headset in call mode. */
    private fun music(own: Boolean): Boolean {
        if (!own) {
            val now = SystemClock.elapsedRealtime()
            if (audio.isMusicActive) played = now
            music = played.let { it != null && now - it < 10_000 }
        }
        return music
    }

    override fun pick(own: Boolean) = pickMic(chosen, all(), music(own))

    // Using a headset's microphone with setCommunicationDevice doesn't change the mode, so Molly doesn't see herself here.
    override val inCall get() = audio.mode == AudioManager.MODE_IN_CALL || audio.mode == AudioManager.MODE_IN_COMMUNICATION

    private inner class Open(private val record: AudioRecord, private val mic: Mic) : Sound {
        private val raw = ShortArray(RATE / 10)
        override val name get() = record.routedDevice?.let(::describe)?.name ?: mic.name
        override val silenced get() = record.activeRecordingConfiguration?.isClientSilenced == true

        override fun read(): FloatArray {
            val n = record.read(raw, 0, raw.size)
            if (n <= 0) throw IOException("The microphone stopped ($n)")
            return FloatArray(n) { raw[it] / 32768f }
        }

        override fun close() {
            try { record.stop() } catch (_: IllegalStateException) {} finally {
                record.release()
                if (mic.headset) audio.clearCommunicationDevice()
            }
        }
    }

    @SuppressLint("MissingPermission")  // HandsFree checks before it listens
    override fun open(mic: Mic): Sound {
        if (mic.headset) {
            val device = headsets().firstOrNull { describe(it).key == mic.key } ?: throw IOException("The headset has gone")
            if (!audio.setCommunicationDevice(device)) throw IOException("The headset's microphone wouldn't open")
        }
        var record: AudioRecord? = null
        try {
            record = AudioRecord.Builder().setAudioSource(if (mic.headset) MediaRecorder.AudioSource.VOICE_COMMUNICATION else MediaRecorder.AudioSource.VOICE_RECOGNITION)
                .setAudioFormat(AudioFormat.Builder().setSampleRate(RATE).setEncoding(AudioFormat.ENCODING_PCM_16BIT).setChannelMask(AudioFormat.CHANNEL_IN_MONO).build())
                .setBufferSizeInBytes(RATE * 2).build()
            audio.getDevices(AudioManager.GET_DEVICES_INPUTS).firstOrNull { describe(it).key == mic.key }?.let { record.preferredDevice = it }
            record.startRecording()
            if (record.recordingState != AudioRecord.RECORDSTATE_RECORDING) throw IOException("The microphone is in use")
            return Open(record, mic)
        } catch (e: Exception) {
            record?.release()
            if (mic.headset) audio.clearCommunicationDevice()  // or the headset would stay in call mode
            throw if (e is IOException) e else IOException("The microphone wouldn't open", e)
        }
    }

    companion object {
        val PHONE = Mic("phone", "This phone", false)
        private val WIRELESS = setOf(AudioDeviceInfo.TYPE_BLUETOOTH_SCO, AudioDeviceInfo.TYPE_BLE_HEADSET)
        private val PLUGGED = setOf(AudioDeviceInfo.TYPE_WIRED_HEADSET, AudioDeviceInfo.TYPE_USB_HEADSET, AudioDeviceInfo.TYPE_USB_DEVICE)
    }
}

fun pickMic(chosen: String, all: List<Mics.Mic>, music: Boolean): Pair<Mics.Mic, String> {
    val phone = all.first { it.key == "phone" }
    if (chosen == "auto") {
        val best = all.last()
        if (!best.headset || !music) return best to ""
        return all.last { !it.headset } to "Not using the microphone on ${best.name} while music plays, so its sound stays good."
    }
    return all.firstOrNull { it.key == chosen }?.let { it to "" } ?: (phone to "${chosen.substringAfter(':')} isn't connected, so this phone's microphone is used.")
}

/** 0 to 1 on the scale the laptop uses: -70 dB is empty, 0 dB is full. */
fun loudness(samples: FloatArray): Float {
    if (samples.isEmpty()) return 0f
    val rms = sqrt(samples.sumOf { (it * it).toDouble() } / samples.size)
    return ((20 * log10(rms + 1e-9) + 70) / 70).toFloat().coerceIn(0f, 1f)
}
