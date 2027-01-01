package app.molly

/** What the call and music parts need from hands-free listening. HandsFree implements it. */
interface Ears {
    /** Hands-free is switched on and running. The microphone can still be closed for a moment, such as while Molly speaks. */
    val on: Boolean

    /** Sound is really coming in. False when, for example, another app has the microphone. */
    val hears: Boolean

    /**
     * Listens for [phrases] for up to [seconds] instead of the wake phrase, then goes back to it. Returns false, doing
     * nothing, when hands-free is off. Otherwise [heard] is called once, on the main thread, with the id, or with null
     * when the time ran out, something else asked to listen, or hands-free was switched off.
     */
    fun listenFor(phrases: List<Phrase>, seconds: Int, heard: (String?) -> Unit): Boolean

    /** Goes back to the wake phrase. What was passed to [listenFor] is not called after this. */
    fun stopListeningFor()
}
