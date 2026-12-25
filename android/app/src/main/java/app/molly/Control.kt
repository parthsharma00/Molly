package app.molly

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow

/** Thrown when work is attempted after Stop or Pause. */
class Stopped : CancellationException("Stopped")

/**
 * Pause is latched: it ends everything in progress and refuses new work until Resume, even after a restart.
 * A token from before a stop stays cancelled afterwards, so halted work can't quietly continue.
 */
class Control(private val store: Store) {
    val paused = MutableStateFlow(store.meta("stopped") == "1")
    @Volatile private var epoch = 0

    inner class Token internal constructor(private val mine: Int) {
        val cancelled: Boolean get() = paused.value || mine != epoch
        fun check() { if (cancelled) throw Stopped() }
    }

    fun token() = Token(epoch)

    /** End what is happening now, but stay ready for the next request. */
    @Synchronized fun interrupt() { epoch++ }

    @Synchronized fun pause() {
        epoch++
        if (paused.value) return
        paused.value = true
        store.setMeta("stopped", "1")
        store.log("control", "Paused on the phone", status = "stopped")
    }

    @Synchronized fun resume() {
        if (!paused.value) return
        paused.value = false
        store.setMeta("stopped", "0")
        store.log("control", "Resumed on the phone")
    }
}
