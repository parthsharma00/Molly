package app.molly

import android.app.SearchManager
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioManager
import android.os.SystemClock
import android.provider.MediaStore
import android.view.KeyEvent
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import kotlin.math.roundToInt

/*
 * Music on this phone, through Android's own media controls. There is no Spotify account, key or library here.
 */

private const val SPOTIFY = "com.spotify.music"

sealed interface MediaCommand {
    data object Play : MediaCommand
    data object Pause : MediaCommand
    data object Next : MediaCommand
    data object Previous : MediaCommand
    data object Playing : MediaCommand
    data object Louder : MediaCommand
    data object Quieter : MediaCommand
    data class Volume(val percent: Int) : MediaCommand
    data class Search(val query: String) : MediaCommand
}

private fun whole(pattern: String) = Regex(pattern, RegexOption.IGNORE_CASE)
private const val SONG = "(?:song|track|tune)"
private const val MUSIC = "(?:(?:the|my|this|that|some) )?(?:music|songs?|tracks?|tunes?|playback|album|playlist|spotify)"
private const val SOUND = "(?:(?:the|my) )?(?:(?:music|spotify) )?(?:volume|music|sound)"
private val LEVELS = mapOf("zero" to 0, "ten" to 10, "twenty" to 20, "thirty" to 30, "forty" to 40, "fifty" to 50, "sixty" to 60, "seventy" to 70,
    "eighty" to 80, "ninety" to 90, "a hundred" to 100, "one hundred" to 100, "half" to 50, "full" to 100, "max" to 100, "maximum" to 100)

private val COMMANDS = listOf(
    MediaCommand.Play to whole("play(?: $MUSIC| something)?|unpause $MUSIC|(?:resume|continue|start)(?: playing)? $MUSIC|(?:resume|continue|start) playing"),
    MediaCommand.Pause to whole("(?:pause|stop)(?: playing)? $MUSIC|(?:pause|stop) playing|turn off $MUSIC|turn $MUSIC off"),
    MediaCommand.Next to whole("(?:(?:play|go to|skip to) )?(?:the )?next $SONG|skip (?:(?:the|this|that) )?$SONG|play next"),
    MediaCommand.Previous to whole("(?:(?:play|go to|go back to|skip to) )?(?:the )?previous $SONG|go back (?:a|one) $SONG"),
    MediaCommand.Playing to whole("what'?(?:s| is) (?:currently |now )?playing(?: now| right now)?|what'?(?:s| is) (?:this|that) $SONG(?: called)?" +
        "|(?:what|which) (?:song|track|music) is (?:this|that|on|playing)(?: now| right now)?|who(?: sings|'?s singing| is singing) (?:this|that)(?: $SONG)?|what am i listening to"),
    MediaCommand.Louder to whole("(?:turn|put) $SOUND up|turn up $SOUND|(?:the )?volume up|(?:raise|increase) (?:the )?volume|make (?:the )?music louder"),
    MediaCommand.Quieter to whole("(?:turn|put) $SOUND down|turn down $SOUND|(?:the )?volume down|(?:lower|decrease|reduce) (?:the )?volume|make (?:the )?music quieter"),
)
/** Too short to be sure about, so they count only while something is playing. */
private val WHILE_PLAYING = listOf(
    MediaCommand.Pause to whole("pause(?: it| that| this)?"),
    MediaCommand.Next to whole("next(?: one)?|skip(?: it| this| that| this one)?"),
    MediaCommand.Previous to whole("previous(?: one)?"),
    MediaCommand.Louder to whole("louder|turn it up"),
    MediaCommand.Quieter to whole("quieter|turn it down"),
)
private val VOLUME = whole("(?:(?:set|turn|put|change|raise|increase|lower|decrease|reduce) )?(?:(?:the|my) )?(?:(?:music|spotify) )?volume(?:(?: up| down)? (?:to|at))? " +
    "(\\d{1,3}|${LEVELS.keys.joinToString("|")})(?: ?%| percent| per cent)?")
private val PLAY = whole("play (.+)")

/** What follows "play" when it isn't about music. Saying "on Spotify" overrules these. */
private val NOT_MUSIC = listOf(
    "(?:as (?:an?|if you|though you)|is (?!this|it\\b)|are (?!you|we)|was|means|does|against (?:me|you|the computer)|along(?: with| to|$)|pretend|with (?:me|us|him|her|them|my|your|the|it)|(?:around|out|up|down|back)(?: with|$))\\b.*",
    "(?:it|this|that)(?: (?:safe|cool|straight|by|out|down|up|off|back|again|later|one|for|to)\\b.*)?",
    "(?:(?:a|an|the|some|another|this|that|my|video|board|card|computer|word) )+(?:[\\w-]+ )?games?\\b.*|games?(?: (?:with|of|on|where)\\b.*)?",
    "(?:the|a) (?:role|part|character)(?: (?:of|in)\\b.*)?|(?:the )?devil'?s advocate\\b.*|(?:dumb|dead|nice|fair|safe|dirty|truant|hooky|hard to get|tricks?|a trick|a joke|a prank)(?: (?:with|on|to)\\b.*)?|(?:google )?store",
    // Games, sports and instruments, alone or with more about playing them. "Hide and Seek by Imogen Heap" is still a song.
    "(?:(?:the|a|some) )?(?:chess|checkers|cards|poker|trivia|charades|hangman|sudoku|scrabble|monopoly|bingo|ludo|uno|minecraft|fortnite|roblox|tag|i spy|hide and seek|truth or dare|(?:20|twenty) questions" +
        "|tic[ -]tac[ -]toe|rock,? paper,? scissors|football|soccer|cricket|tennis|badminton|basketball|volleyball|hockey|golf|baseball|rugby|squash|table tennis|pool|sports?" +
        "|piano|guitar|violin|drums?|flute|cello|keyboard|ukulele|trumpet|saxophone|instruments?)(?: (?:with|against|at|in|on|for|to|better|well|online|together|now|today|tonight|tomorrow|later|this|every|and|or)\\b.*)?",
    ".* on (?:(?:the|my) )?(?:youtube(?: music)?|netflix|tv|telly|apple music|amazon music|soundcloud|xbox|playstation|ps5|switch|computer|laptop|pc|windows|speakers?)",
    // For later, or more than one request: playing it now would be wrong.
    ".*\\b(?:at|in|for|after) (?:\\d+|an?|half an)(?::\\d\\d)? ?(?:am|pm|o'clock|min(?:ute)?s?|hours?|sec(?:ond)?s?)\\b.*|.* tomorrow (?:morning|afternoon|evening|night)|.* every (?:day|morning|evening|night)|.* when i .*",
    ".*\\band (?:then |also )?(?:remind|add|set|tell|open|turn|send|call|what|how)\\b.*",
).map { Regex(it, setOf(RegexOption.IGNORE_CASE, RegexOption.DOT_MATCHES_ALL)) }

/** The music command that [text] is, or null. The whole phrase must match. [playing]: whether music is on, when a word such as "pause" is enough. */
fun mediaCommand(text: String, playing: Boolean = false): MediaCommand? {
    val asked = clean(text).replace(Regex("(?:,? (?:please|for me))+$", RegexOption.IGNORE_CASE), "")
    val said = asked.replace(Regex(" (?:on|in|from|with|using) spotify$", RegexOption.IGNORE_CASE), "")
    val onSpotify = said != asked
    (if (playing) COMMANDS + WHILE_PLAYING else COMMANDS).firstOrNull { it.second.matches(said) }?.let { return it.first }
    VOLUME.matchEntire(said)?.let { val level = it.groupValues[1].lowercase(); return MediaCommand.Volume(LEVELS[level] ?: level.toInt()) }
    val wanted = PLAY.matchEntire(said)?.groupValues?.get(1) ?: return null
    if (!onSpotify && (wanted.split(' ').size > 12 || NOT_MUSIC.any { it.matches(wanted) })) return null
    val query = wanted.replace(Regex("^(?:me|us) (?=(?:some|a|the|something)\\b)|^(?:me |us )?the $SONG (?:called |named )?(?=\\S)", RegexOption.IGNORE_CASE), "").trim(' ', '"', '\'', ',')
    return if (query.any(Char::isLetterOrDigit)) MediaCommand.Search(query) else null
}

/**
 * Controls whatever plays music on this phone, with the same keys as a headset. Android tells only apps with notification
 * access which song is playing. Molly doesn't ask for that: it reaches every message, and Play Protect blocks apps that have it.
 * [run] waits a few seconds to see what happened, so don't call it on the main thread.
 */
class Media(private val context: Context) {
    private val audio = context.getSystemService(AudioManager::class.java)
    val playing: Boolean get() = audio.isMusicActive

    private fun seen(milliseconds: Long, check: () -> Boolean): Boolean {
        val end = SystemClock.uptimeMillis() + milliseconds
        while (!check()) { if (SystemClock.uptimeMillis() >= end) return false; Thread.sleep(100) }
        return true
    }

    /** Android passes this to the app that is playing, or the one used last. */
    private fun press(key: Int) { for (action in listOf(KeyEvent.ACTION_DOWN, KeyEvent.ACTION_UP)) audio.dispatchMediaKeyEvent(KeyEvent(action, key)) }

    /** Does it, looks at what happened, and returns a sentence about that. */
    fun run(command: MediaCommand): String = when (command) {
        MediaCommand.Play -> play()
        MediaCommand.Pause -> pause()
        MediaCommand.Next -> skip("next", KeyEvent.KEYCODE_MEDIA_NEXT)
        MediaCommand.Previous -> skip("previous", KeyEvent.KEYCODE_MEDIA_PREVIOUS)
        MediaCommand.Playing -> if (playing) "Something is playing, but I can't see which song." else NOTHING
        MediaCommand.Louder -> volume { now, max -> now + maxOf(1, max / 10) }
        MediaCommand.Quieter -> volume { now, max -> now - maxOf(1, max / 10) }
        is MediaCommand.Volume -> if (command.percent > 100) "The volume goes from 0 to 100 percent."
            else volume(command.percent) { _, max -> (command.percent * max / 100f).roundToInt() }
        is MediaCommand.Search -> search(command.query)
    }

    private fun play(): String {
        if (playing) return "Something is already playing."
        press(KeyEvent.KEYCODE_MEDIA_PLAY)
        return if (seen(4000) { playing }) "Something is playing now." else "I pressed play, but nothing has started. Open your music app once, then ask again."
    }

    private fun pause(): String {
        if (!playing) return NOTHING
        press(KeyEvent.KEYCODE_MEDIA_PAUSE)
        return if (seen(3000) { !playing }) "The music has stopped." else "I pressed pause, but something is still playing."
    }

    private fun skip(which: String, key: Int): String {
        if (!playing) return NOTHING
        press(key)
        return "I asked for the $which song, but I can't see whether it changed."
    }

    private fun volume(percent: Int? = null, change: (now: Int, max: Int) -> Int): String {
        fun level() = audio.getStreamVolume(AudioManager.STREAM_MUSIC)
        val max = audio.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
        fun percentOf(level: Int) = (level * 100f / max).roundToInt()
        val before = level()
        val wanted = change(before, max).coerceIn(0, max)
        if (wanted == before) return "The volume is already about ${percent ?: percentOf(before)} percent."
        try { audio.setStreamVolume(AudioManager.STREAM_MUSIC, wanted, AudioManager.FLAG_SHOW_UI) }
        catch (_: SecurityException) { return "Android didn't let me change the volume." }
        return if (seen(1500) { level() == wanted }) "The volume is now about ${percent ?: percentOf(wanted)} percent."
            else "I asked for ${percent ?: percentOf(wanted)} percent, but the volume is at ${percentOf(level())} percent. Android may be limiting it."
    }

    /** Asks the Spotify app to open and play [query]. */
    private fun search(query: String): String {
        try { context.packageManager.getApplicationInfo(SPOTIFY, 0) } catch (_: PackageManager.NameNotFoundException) {
            return "Spotify isn't installed on this phone, so I can't play \"$query\"."
        }
        // Android silently ignores apps that open others from the background.
        if (!(context.applicationContext as MollyApp).onScreen) return "I can't open Spotify while Molly isn't on the screen, so nothing was played. Open Molly and ask again."
        val before = playing
        try {
            context.startActivity(Intent(MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH).setPackage(SPOTIFY).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                .putExtra(MediaStore.EXTRA_MEDIA_FOCUS, "vnd.android.cursor.item/*").putExtra(SearchManager.QUERY, query))
        } catch (_: ActivityNotFoundException) { return "This version of Spotify doesn't accept searches from other apps." }
        catch (_: SecurityException) { return "Spotify didn't let me send it a search." }
        return if (!before && seen(6000) { playing }) "I asked Spotify for \"$query\" and something started playing. I can't see which song, and Spotify Free may play something similar instead."
            else "I asked Spotify for \"$query\", but I can't tell whether it's playing."
    }

    private companion object { const val NOTHING = "I can't hear anything playing on this phone." }
}

@Composable
fun MediaSettings() {
    Text("Music", style = MaterialTheme.typography.titleMedium)
    Quiet("Say \"pause the music\", \"next song\", \"volume to 30 percent\" or \"play Blinding Lights on Spotify\". There's nothing to sign in to or turn on. " +
        "Molly can't see which song is playing. What plays depends on your Spotify plan.")
}
