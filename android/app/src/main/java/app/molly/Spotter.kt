package app.molly

import java.io.Closeable

/** Something to listen for. [id] is what comes back when it is heard, and [words] is what has to be said. */
data class Phrase(val id: String, val words: String)

/** Finds a few fixed phrases in sound, on the phone. It knows no other words, and nothing it hears is kept. */
interface Spotter : Closeable {
    /** [samples] are 16 kHz mono, -1 to 1. Returns the id of a phrase that has just been completed, or null. */
    fun hear(samples: FloatArray): String?
}

/** Makes a [Spotter], or null when its files aren't in this build. */
fun interface SpotterSource { fun open(phrases: List<Phrase>): Spotter? }

/** The listener in this build. */
fun spotters(app: MollyApp) = SpotterSource { null }
