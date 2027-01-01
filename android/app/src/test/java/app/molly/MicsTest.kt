package app.molly

import org.junit.Assert.*
import org.junit.Test

class MicsTest {
    private val phone = Mics.PHONE
    private val bike = Mics.Mic("bt:Bike", "Bike", true)
    private val wired = Mics.Mic("wire:Cable", "Cable", false)

    @Test fun automaticPrefersAHeadsetButNotOverMusic() {
        assertEquals(phone to "", pickMic("auto", listOf(phone), true))
        assertEquals(bike to "", pickMic("auto", listOf(phone, bike), false))
        val (mic, why) = pickMic("auto", listOf(phone, bike), true)
        assertTrue(mic == phone && "Bike" in why)
        assertEquals(wired to "", pickMic("auto", listOf(phone, wired), true))
        assertEquals(bike to "", pickMic("auto", listOf(phone, wired, bike), false))
        assertEquals(wired, pickMic("auto", listOf(phone, wired, bike), true).first)
    }

    @Test fun aChosenHeadsetIsKeptAndItsAbsenceIsSaid() {
        assertEquals(bike to "", pickMic("bt:Bike", listOf(phone, bike), true))
        val (mic, why) = pickMic("bt:Bike", listOf(phone), false)
        assertTrue(mic == phone && why.startsWith("Bike isn't connected"))
        assertEquals(phone to "", pickMic("phone", listOf(phone, bike), false))
    }

    @Test fun loudnessRunsFromSilenceToFull() {
        assertEquals(0f, loudness(FloatArray(1600)), 0f)
        assertEquals(1f, loudness(FloatArray(1600) { 1f }), 0.01f)
        assertEquals(0.36f, loudness(FloatArray(1600) { 0.0056f }), 0.02f)  // -45 dB
    }
}
