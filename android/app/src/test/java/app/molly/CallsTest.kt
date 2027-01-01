package app.molly

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** One incoming call at a time, with a pretend phone, ears and clock. */
class CallsTest {
    private val said = mutableListOf<String>()
    private val done = mutableListOf<String>()
    private var speechWorks = true
    private var spokenToTheEnd = true
    private var hushed = 0
    private var now = 0L
    private val timers = mutableListOf<Pair<Long, () -> Unit>>()

    private val phone = object : Phone {
        override var state = CallState.RINGING
        override var announce = true
        override var answer = true
        override var quiet = false
        override var sounding = true
        var allowed = true
        var works = true
        val names = mutableMapOf("0700 1" to "Sam")
        var slow: (() -> Unit)? = null
        var wait = false
        override fun name(number: String, then: (String?) -> Unit) { val work = { then(names[number]) }; if (wait) slow = work else work() }
        override fun emergency(number: String) = number == "112"
        override fun accept() = act("accept", CallState.BUSY)
        override fun decline() = act("decline", CallState.IDLE)
        private fun act(what: String, next: CallState): Boolean { done += what; if (allowed && works) state = next; return allowed }
    }

    private val ears = object : Ears {
        override var on = true
        override var hears = true
        var phrases = emptyList<String>()
        var heard: ((String?) -> Unit)? = null
        override fun listenFor(phrases: List<Phrase>, seconds: Int, heard: (String?) -> Unit): Boolean {
            if (on) { this.phrases = phrases.map { it.words }; this.heard = heard }
            return on
        }
        override fun stopListeningFor() { phrases = emptyList() }  // keeps heard, so a test can deliver a phrase late
    }

    private val flow = CallFlow(phone, ears, { text, then -> said += text; if (speechWorks) then(spokenToTheEnd) }, { hushed++ }, { ms, work -> timers += now + ms to work })

    private fun pass(ms: Long) {
        val until = now + ms
        while (true) {
            val next = timers.filter { it.first <= until }.minByOrNull { it.first } ?: break
            timers.remove(next); now = next.first; next.second()
        }
        now = until
    }
    private fun hear(id: String?) = ears.heard!!(id)

    @Test fun knownCallerAnswered() {
        flow.ringing("0700 1")
        assertEquals(listOf("Sam is calling."), said)
        assertEquals(listOf("Molly answer", "Molly decline"), ears.phrases)
        hear("answer")
        assertEquals("Answering.", said.last())
        assertEquals(listOf("Molly cancel"), ears.phrases)
        pass(CallFlow.CANCEL_WAIT - 1)
        assertTrue(done.isEmpty())
        pass(1)
        flow.inCall()
        pass(60_000)
        assertEquals(listOf("accept"), done)
        assertEquals(2, said.size)
    }

    @Test fun declined() {
        flow.ringing("0700 1"); hear("decline"); pass(CallFlow.CANCEL_WAIT); flow.ended(); pass(60_000)
        assertEquals(listOf("decline"), done)
        assertEquals("Declining.", said.last())
    }

    @Test fun unknownCallerAndNumberNeverSpoken() {
        flow.ringing("0700 999")
        assertEquals(listOf("An unknown number is calling."), said)
    }

    @Test fun privateCaller() {
        for (hidden in listOf("", "-2", "anonymous")) {
            said.clear(); phone.state = CallState.RINGING
            flow.ringing(hidden); pass(CallFlow.NUMBER_WAIT)
            assertEquals(hidden, listOf("A private number is calling."), said)
            flow.ended()
        }
    }

    @Test fun toldTwiceSpeaksOnce() {
        flow.ringing(null)
        assertTrue(said.isEmpty())
        pass(200); flow.ringing("0700 1"); flow.ringing(null); pass(5_000)
        assertEquals(listOf("Sam is calling."), said)
        flow.ended(); said.clear()
        flow.ringing("0700 1"); flow.ringing(null); pass(5_000)
        assertEquals(listOf("Sam is calling."), said)
    }

    @Test fun withoutCallLogOrContacts() {
        flow.ringing(null); pass(CallFlow.NUMBER_WAIT)
        assertEquals(listOf("An unknown number is calling."), said)
        flow.ended(); said.clear(); phone.names.clear()
        flow.ringing("0700 1")
        assertEquals(listOf("An unknown number is calling."), said)
    }

    @Test fun answeredByHand() {
        flow.ringing("0700 1")
        phone.state = CallState.BUSY; flow.inCall()
        assertTrue(ears.phrases.isEmpty())
        hear("decline"); pass(60_000)
        assertTrue(done.isEmpty())
    }

    @Test fun answeredByHandWhileMollySpeaksOrWaits() {
        speechWorks = false
        flow.ringing("0700 1"); flow.inCall()
        assertEquals(1, hushed)
        flow.ended(); speechWorks = true
        flow.ringing("0700 1"); hear("decline"); pass(1_000)
        phone.state = CallState.BUSY; flow.inCall(); pass(60_000)
        assertTrue(done.isEmpty())
    }

    @Test fun cancelled() {
        flow.ringing("0700 1"); hear("answer"); pass(1_000); hear("cancel"); flow.ringing("0700 1"); pass(60_000)
        assertTrue(done.isEmpty())
        assertEquals("Cancelled.", said.last())
        assertTrue(ears.phrases.isEmpty())
    }

    @Test fun latePhraseAfterRingingStopped() {
        flow.ringing("0700 1")
        phone.state = CallState.IDLE  // Android's message about it hasn't arrived yet
        hear("answer"); pass(60_000)
        assertTrue(done.isEmpty())
        flow.ended()
        hear("answer"); pass(60_000)
        assertTrue(done.isEmpty())
        assertEquals(1, said.size)
    }

    @Test fun stopsRingingDuringTheWait() {
        flow.ringing("0700 1"); hear("answer"); phone.state = CallState.IDLE; pass(600)
        assertTrue(ears.phrases.isEmpty())
        phone.state = CallState.RINGING; pass(60_000)
        assertTrue(done.isEmpty())
    }

    @Test fun oldPhraseDoesNothingToTheNextCall() {
        flow.ringing("0700 1")
        val old = ears.heard!!
        flow.ended(); flow.ringing("0700 999"); old("answer"); pass(10_000)
        assertTrue(done.isEmpty())
    }

    @Test fun secondCallIsLeftAlone() {
        phone.state = CallState.BUSY; flow.inCall()
        phone.state = CallState.RINGING; flow.ringing("0700 1"); pass(60_000)  // even if the phone only says "ringing"
        flow.ended(); phone.state = CallState.BUSY; flow.ringing("0700 1"); pass(60_000)  // Molly started during a call
        assertTrue(said.isEmpty())
        flow.ended(); phone.state = CallState.RINGING; flow.ringing("0700 1")
        assertEquals(1, said.size)
    }

    @Test fun anotherNumberWhileRinging() {
        flow.ringing("0700 1"); hear("answer"); flow.ringing("0700 2"); pass(60_000)
        assertTrue(done.isEmpty())
    }

    @Test fun nothingHeard() {
        flow.ringing("0700 1"); pass(30_000); hear(null); pass(60_000); flow.ringing(null); pass(5_000)
        assertTrue(done.isEmpty())
        assertEquals(1, said.size)
    }

    @Test fun androidRefuses() {
        phone.allowed = false
        flow.ringing("0700 1"); hear("answer"); pass(CallFlow.CANCEL_WAIT)
        assertEquals("I couldn't answer the call. Please use the phone's own buttons.", said.last())
        pass(60_000)
        assertEquals(listOf("accept"), done)
        assertEquals(3, said.size)
    }

    @Test fun noEffect() {
        phone.works = false
        flow.ringing("0700 1"); hear("decline"); pass(CallFlow.CANCEL_WAIT + CallFlow.CHECK_WAIT)
        assertEquals("I couldn't decline the call. Please use the phone's own buttons.", said.last())
        pass(60_000)
        assertEquals(listOf("decline"), done)
    }

    @Test fun optionsAreSeparate() {
        phone.answer = false
        flow.ringing("0700 1"); assertEquals(1, said.size); assertTrue(ears.phrases.isEmpty())
        flow.ended(); said.clear(); phone.answer = true; phone.announce = false
        flow.ringing("0700 1"); assertTrue(said.isEmpty()); assertEquals(2, ears.phrases.size)
        flow.ended(); phone.answer = false
        flow.ringing("0700 1"); assertTrue(said.isEmpty()); assertTrue(ears.phrases.isEmpty())
    }

    @Test fun earsOffOnlyAnnounces() {
        ears.on = false
        flow.ringing("0700 1"); pass(60_000)
        assertEquals(1, said.size); assertTrue(ears.phrases.isEmpty())
    }

    @Test fun quietPhoneOrPausedMolly() {
        phone.quiet = true
        flow.ringing("0700 1"); pass(60_000)
        assertTrue(said.isEmpty()); assertTrue(ears.phrases.isEmpty())
        flow.ended(); phone.quiet = false
        flow.ringing("0700 1"); hear("answer"); phone.quiet = true; pass(60_000)
        assertTrue(done.isEmpty())
    }

    @Test fun stopButton() {
        flow.ringing("0700 1"); hear("answer"); flow.stop(); pass(60_000)
        assertTrue(done.isEmpty())
    }

    @Test fun switchedOffDuringTheWait() {
        flow.ringing("0700 1"); hear("answer"); phone.answer = false; pass(60_000)
        assertTrue(done.isEmpty())
    }

    @Test fun nothingHappensUnsaid() {
        phone.announce = false; speechWorks = false
        flow.ringing("0700 1"); hear("answer"); pass(60_000)
        assertTrue(done.isEmpty())
    }

    @Test fun nothingHappensWhenSpeechFailsOrIsCutShort() {
        flow.ringing("0700 1")
        spokenToTheEnd = false
        hear("answer"); pass(60_000)
        assertTrue(done.isEmpty()); assertTrue(ears.phrases.isEmpty())
        flow.ended(); flow.ringing("0700 1"); pass(60_000)  // nor is anything listened for after an announcement that failed
        assertTrue(done.isEmpty()); assertTrue(ears.phrases.isEmpty())
    }

    @Test fun ringtoneStopsBeforeAndroidSaysTheCallIsAnswered() {
        for (what in listOf("decline", "answer")) {
            phone.sounding = true; phone.state = CallState.RINGING
            flow.ringing("0700 1"); hear(what); pass(CallFlow.CANCEL_WAIT - 1)
            val before = said.size
            phone.sounding = false; pass(500); phone.state = CallState.BUSY; pass(60_000)
            assertTrue(what, done.isEmpty()); assertEquals(before, said.size)
            flow.ended()
        }
    }

    @Test fun noRingtoneNoDeclining() {
        phone.sounding = false  // none chosen, or one that Android doesn't report
        flow.ringing("0700 1"); hear("decline"); pass(60_000)
        assertTrue(done.isEmpty())
        assertEquals("I couldn't decline the call. Please use the phone's own buttons.", said.last())
        assertFalse("Declining." in said)
        flow.ended(); flow.ringing("0700 1"); hear("answer"); pass(CallFlow.CANCEL_WAIT)
        assertEquals(listOf("accept"), done)
    }

    @Test fun ringtoneStopsButThePhoneKeepsRinging() {
        flow.ringing("0700 1"); hear("decline"); pass(1_000); phone.sounding = false; pass(60_000)
        assertTrue(done.isEmpty())
        assertEquals("I couldn't decline the call. Please use the phone's own buttons.", said.last())
    }

    @Test fun noWordsIntoACallAnsweredByHand() {
        flow.ringing("0700 1"); hear("decline"); pass(CallFlow.CANCEL_WAIT - 1)
        phone.allowed = false; pass(1)
        val before = said.size
        flow.ended(); phone.allowed = true; phone.works = false
        flow.ringing("0700 1"); hear("decline"); pass(CallFlow.CANCEL_WAIT); phone.state = CallState.BUSY; pass(60_000)
        assertEquals(before + 2, said.size)  // the caller and "Declining.", but no complaint
    }

    @Test fun handsFreeSwitchedOff() {
        flow.ringing("0700 1"); hear("answer"); hear(null); pass(60_000)
        assertTrue(done.isEmpty())
        flow.ended(); flow.ringing("0700 1"); hear(null); pass(60_000)
        assertTrue(done.isEmpty())
    }

    @Test fun anotherAppTakesTheMicrophoneDuringTheWait() {
        flow.ringing("0700 1"); hear("answer"); ears.hears = false; pass(60_000)
        assertTrue(done.isEmpty())
    }

    @Test fun nameFoundTooLate() {
        phone.wait = true
        flow.ringing("0700 1"); phone.state = CallState.IDLE; flow.ended(); phone.slow!!(); pass(60_000)
        assertTrue(said.isEmpty())
        phone.state = CallState.RINGING
        flow.ringing("0700 1"); phone.state = CallState.BUSY; phone.slow!!()
        assertTrue(said.isEmpty())
    }

    @Test fun emergencyNumberIsNotOffered() {
        flow.ringing("112"); pass(60_000)
        assertTrue(ears.phrases.isEmpty())
        assertFalse(said.isEmpty())
    }
}
