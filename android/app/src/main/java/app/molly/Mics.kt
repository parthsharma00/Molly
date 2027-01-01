package app.molly

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import java.io.Closeable
import java.io.IOException
import kotlin.math.log10
import kotlin.math.sqrt

const val RATE = 16_000

/**
 * Which microphone hands-free listening uses. Android records from one at a time. A Bluetooth headset's microphone
 * only works in call mode, which makes music on that headset stop or sound like a phone call.
 */
class Mics(context: Context, private val store: Store) {
    private val audio = context.getSystemService(AudioManager::class.java)

    data class Mic(val key: String, val name: String, val headset: Boolean)

    /** auto: the headset when one is connected and no music is playing, otherwise the phone. Or the key of one of [all]. */
    var chosen: String get() = store.meta("mic") ?: "auto"; set(v) = store.setMeta("mic", v)

    fun all(): List<Mic> = (audio.getDevices(AudioManager.GET_DEVICES_INPUTS).filter { it.type in PLUGGED } + headsets()).map(::describe).distinctBy { it.key }
        .let { listOf(PHONE) + it }

    private fun headsets() = audio.availableCommunicationDevices.filter { it.type in WIRELESS }
    private fun describe(d: AudioDeviceInfo) = Mic("${if (d.type in WIRELESS) "bt" else "wire"}:${d.productName}", "${d.productName}", d.type in WIRELESS)

    /** The microphone to use now, and why it isn't the chosen one. */
    fun pick(): Pair<Mic, String> = pickMic(chosen, all(), audio.isMusicActive)

    /** True while a phone or internet call has the sound, when Molly must keep out. */
    val inCall get() = audio.mode == AudioManager.MODE_IN_CALL || audio.mode == AudioManager.MODE_IN_COMMUNICATION

    /** An open microphone. [name] is what Android says it is really recording from. */
    inner class Open(private val record: AudioRecord, private val mic: Mic) : Closeable {
        private val raw = ShortArray(RATE / 10)
        val name get() = record.routedDevice?.let { if (it.type == AudioDeviceInfo.TYPE_BUILTIN_MIC) PHONE.name else "${it.productName}" } ?: mic.name
        /** Another app has the microphone, so Android gives Molly silence. */
        val silenced get() = record.activeRecordingConfiguration?.isClientSilenced == true

        /** The next tenth of a second. */
        fun read(): FloatArray {
            val n = record.read(raw, 0, raw.size)
            if (n <= 0) throw IOException("The microphone stopped ($n)")
            return FloatArray(n) { raw[it] / 32768f }
        }

        override fun close() {
            try { record.stop() } catch (_: IllegalStateException) {}
            record.release()
            if (mic.headset) audio.clearCommunicationDevice()
        }
    }

    @SuppressLint("MissingPermission")  // HandsFree checks before it listens
    fun open(mic: Mic): Open {
        if (mic.headset) {
            val device = headsets().firstOrNull { describe(it).key == mic.key } ?: throw IOException("The headset has gone")
            if (!audio.setCommunicationDevice(device)) throw IOException("The headset's microphone wouldn't open")
        }
        val record = try {
            AudioRecord.Builder().setAudioSource(if (mic.headset) MediaRecorder.AudioSource.VOICE_COMMUNICATION else MediaRecorder.AudioSource.VOICE_RECOGNITION)
                .setAudioFormat(AudioFormat.Builder().setSampleRate(RATE).setEncoding(AudioFormat.ENCODING_PCM_16BIT).setChannelMask(AudioFormat.CHANNEL_IN_MONO).build())
                .setBufferSizeInBytes(RATE * 2).build()
        } catch (e: UnsupportedOperationException) {
            if (mic.headset) audio.clearCommunicationDevice()
            throw IOException("The microphone wouldn't open", e)
        }
        val open = Open(record, mic)
        audio.getDevices(AudioManager.GET_DEVICES_INPUTS).firstOrNull { describe(it).key == mic.key || mic == PHONE && it.type == AudioDeviceInfo.TYPE_BUILTIN_MIC }
            ?.let { record.preferredDevice = it }
        record.startRecording()
        if (record.recordingState != AudioRecord.RECORDSTATE_RECORDING) { open.close(); throw IOException("The microphone is in use") }
        return open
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
        val other = all.lastOrNull { it != phone } ?: return phone to ""
        return if (other.headset && music) phone to "Using this phone's microphone while music plays, so the sound on ${other.name} stays good." else other to ""
    }
    return all.firstOrNull { it.key == chosen }?.let { it to "" } ?: (phone to "${chosen.substringAfter(':')} isn't connected, so this phone's microphone is used.")
}

/** 0 to 1 on the scale the laptop uses: -70 dB is empty, 0 dB is full. */
fun loudness(samples: FloatArray): Float {
    if (samples.isEmpty()) return 0f
    val rms = sqrt(samples.sumOf { (it * it).toDouble() } / samples.size)
    return ((20 * log10(rms + 1e-9) + 70) / 70).toFloat().coerceIn(0f, 1f)
}
