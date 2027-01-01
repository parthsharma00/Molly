package app.molly

/** What the call and music parts need from hands-free listening. HandsFree implements it. */
interface Ears {
    /** Hands-free is switched on by the user and has the microphone. */
    val on: Boolean

    /**
     * Listens for [phrases] for up to [seconds] instead of the wake phrase, then goes back to it. [heard] gets the id,
     * or null when the time ran out. Returns false, doing nothing, when hands-free is off.
     */
    fun listenFor(phrases: List<Phrase>, seconds: Int, heard: (String?) -> Unit): Boolean

    fun stopListeningFor()
}
