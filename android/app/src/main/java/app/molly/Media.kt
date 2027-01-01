package app.molly

import android.app.NotificationManager
import android.app.SearchManager
import android.content.ActivityNotFoundException
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioManager
import android.media.MediaMetadata
import android.media.session.MediaController
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.os.SystemClock
import android.provider.MediaStore
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.view.KeyEvent
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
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
    /** [onSpotify]: the user named Spotify, so no other app will do. */
    data class Search(val query: String, val onSpotify: Boolean) : MediaCommand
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
    return if (query.any(Char::isLetterOrDigit)) MediaCommand.Search(query, onSpotify) else null
}

/** Whether a song that started looks like the one asked for. */
fun looksLike(query: String, title: String, artist: String): Boolean {
    fun words(s: String) = Regex("[\\p{L}\\p{N}]+").findAll(s.lowercase()).map { it.value }.toSet() - setOf("the", "a", "an", "by", "some", "of", "and", "song", "songs", "music")
    val by = Regex("(.+) by (.+)", RegexOption.IGNORE_CASE).matchEntire(query)
    val name = words(by?.groupValues?.get(1) ?: query)
    val who = by?.let { words(it.groupValues[2]) }.orEmpty()
    if (who.isNotEmpty() && name.isEmpty()) return words(artist).any { it in who }
    return words(if (by != null) title else "$title $artist").any { it in name }
}

/** Android lists what is playing only for apps with notification access. Molly needs the list, so this exists, and it ignores every notification. */
class MediaAccess : NotificationListenerService()

private data class Track(val title: String, val artist: String) {
    override fun toString() = if (artist.isEmpty()) title else "$title by $artist"
}

/** Controls whatever plays music on this phone. [run] waits a few seconds to see what happened, so don't call it on the main thread. */
class Media(private val context: Context) {
    private val audio = context.getSystemService(AudioManager::class.java)
    private val listener = ComponentName(context, MediaAccess::class.java)

    /** Whether the user has let Molly see what is playing. */
    val access: Boolean get() = context.getSystemService(NotificationManager::class.java).isNotificationListenerAccessGranted(listener)
    val playing: Boolean get() = if (access) sessions().any { it.active } else audio.isMusicActive

    private val MediaController.active get() = playbackState?.isActive == true
    private val MediaController.started get() = playbackState?.state == PlaybackState.STATE_PLAYING
    private val MediaController.track: Track? get() = metadata?.let { m ->
        val title = m.getString(MediaMetadata.METADATA_KEY_TITLE) ?: m.getString(MediaMetadata.METADATA_KEY_DISPLAY_TITLE)
        title?.takeIf { it.isNotBlank() }?.let { Track(it, m.getString(MediaMetadata.METADATA_KEY_ARTIST).orEmpty()) }
    }
    private val MediaController.app: String get() = if (packageName == SPOTIFY) "Spotify" else try {
        context.packageManager.run { getApplicationLabel(getApplicationInfo(packageName, 0)).toString() }
    } catch (_: PackageManager.NameNotFoundException) { "the music app" }  // Android hides most apps from each other
    private val MediaController.appFirst: String get() = app.replaceFirstChar { it.uppercase() }  // at the start of a sentence
    private val MediaController.song get() = track?.toString() ?: "something, but it doesn't say what"

    private fun sessions(): List<MediaController> = try {
        context.getSystemService(MediaSessionManager::class.java).getActiveSessions(listener)
    } catch (_: SecurityException) { emptyList() }
    private fun spotify() = sessions().firstOrNull { it.packageName == SPOTIFY }
    /** What a command is about: whatever is playing now, then Spotify, then the app used last. */
    private fun current() = sessions().let { all -> all.filter { it.active }.let { on -> on.firstOrNull { it.packageName == SPOTIFY } ?: on.firstOrNull() }
        ?: all.firstOrNull { it.packageName == SPOTIFY } ?: all.firstOrNull() }

    /** Several apps are playing and none is Spotify, so there is no telling which one is meant. */
    private fun unclear() = sessions().filter { it.active }.let { on -> on.size > 1 && on.none { it.packageName == SPOTIFY } }
    private fun others(player: MediaController) = if (sessions().any { it.active && it.sessionToken != player.sessionToken }) " Another app is playing too." else ""

    private fun seen(milliseconds: Long, check: () -> Boolean): Boolean {
        val end = SystemClock.uptimeMillis() + milliseconds
        while (!check()) { if (SystemClock.uptimeMillis() >= end) return false; Thread.sleep(100) }
        return true
    }

    private fun press(key: Int) { for (action in listOf(KeyEvent.ACTION_DOWN, KeyEvent.ACTION_UP)) audio.dispatchMediaKeyEvent(KeyEvent(action, key)) }

    /** Does it, looks at what happened, and returns a sentence about that. */
    fun run(command: MediaCommand): String = when (command) {
        MediaCommand.Play -> play()
        MediaCommand.Pause -> pause()
        MediaCommand.Next -> skip(true)
        MediaCommand.Previous -> skip(false)
        MediaCommand.Playing -> whatsPlaying()
        MediaCommand.Louder -> volume { now, max -> now + maxOf(1, max / 10) }
        MediaCommand.Quieter -> volume { now, max -> now - maxOf(1, max / 10) }
        is MediaCommand.Volume -> if (command.percent > 100) "The volume goes from 0 to 100 percent."
            else volume(command.percent) { _, max -> (command.percent * max / 100f).roundToInt() }
        is MediaCommand.Search -> search(command)
    }

    private fun play(): String {
        val player = current()
        if (player == null) {
            if (playing) return "Something is already playing."
            press(KeyEvent.KEYCODE_MEDIA_PLAY)  // Android passes this to the music app used last
            if (!seen(4000) { playing }) return "I pressed play, but nothing has started. Open your music app once, then ask again."
            return current()?.let { "${it.appFirst} is playing ${it.song}." } ?: "Something is playing now. $CANT_SEE"
        }
        if (player.started) return "${player.appFirst} is already playing ${player.song}." + others(player)
        player.transportControls.play()
        return (if (seen(4000) { player.started }) "${player.appFirst} is playing ${player.song}." else "I asked ${player.app} to play, but it hasn't started.") + others(player)
    }

    private fun pause(): String {
        if (!playing) return NOTHING
        if (unclear()) return UNCLEAR
        val player = current()
        if (player == null) {
            press(KeyEvent.KEYCODE_MEDIA_PAUSE)
            return if (seen(3000) { !playing }) "The music has stopped." else "I pressed pause, but something is still playing."
        }
        player.transportControls.pause()
        return (if (seen(3000) { !player.active }) "Paused ${player.app}." else "I asked ${player.app} to pause, but it's still playing.") + others(player)
    }

    private fun skip(forward: Boolean): String {
        val which = if (forward) "next" else "previous"
        if (unclear()) return UNCLEAR
        val player = current()
        if (player == null) {
            if (access || !playing) return NOTHING
            press(if (forward) KeyEvent.KEYCODE_MEDIA_NEXT else KeyEvent.KEYCODE_MEDIA_PREVIOUS)
            return "I asked for the $which song. $CANT_SEE"
        }
        val before = player.track
        val at = player.playbackState?.position ?: 0
        if (forward) player.transportControls.skipToNext() else player.transportControls.skipToPrevious()
        if (seen(3000) { player.track.let { it != null && it != before } }) return if (player.active) "${player.appFirst} is playing ${player.song}." + others(player) else "${player.appFirst} moved to ${player.song}, but it's paused."
        // Most players go back to the start of the song first.
        if (!forward && before != null && at > 3000 && (player.playbackState?.position ?: at) < at) return "Back to the start of $before."
        return "I asked ${player.app} for the $which song, but didn't see it change." + if (player.packageName == SPOTIFY) " Spotify Free may limit skipping." else ""
    }

    private fun whatsPlaying(): String {
        if (!access) return if (playing) "Something is playing. $CANT_SEE" else NOTHING
        val on = sessions().filter { it.active }
        if (on.isNotEmpty()) return on.joinToString(" ") { "${it.appFirst} is playing ${it.song}." }
        val player = current() ?: return NOTHING
        return "Nothing is playing. ${player.appFirst} is paused" + (player.track?.let { " on $it." } ?: ".")
    }

    private fun volume(percent: Int? = null, change: (now: Int, max: Int) -> Int): String {
        // Music sent to a speaker or TV has its own volume.
        val remote = current()?.takeIf { it.active && it.playbackInfo.playbackType == MediaController.PlaybackInfo.PLAYBACK_TYPE_REMOTE }
        fun level() = remote?.playbackInfo?.currentVolume ?: audio.getStreamVolume(AudioManager.STREAM_MUSIC)
        val max = remote?.playbackInfo?.maxVolume ?: audio.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
        if (max <= 0) return "The volume can't be changed from here."
        fun percentOf(level: Int) = (level * 100f / max).roundToInt()
        val before = level()
        val wanted = change(before, max).coerceIn(0, max)
        if (wanted == before) return "The volume is already about ${percent ?: percentOf(before)} percent."
        try {
            if (remote != null) remote.setVolumeTo(wanted, AudioManager.FLAG_SHOW_UI) else audio.setStreamVolume(AudioManager.STREAM_MUSIC, wanted, AudioManager.FLAG_SHOW_UI)
        } catch (_: SecurityException) { return "Android didn't let me change the volume." }
        return if (seen(1500) { level() == wanted }) "The volume is now about ${percent ?: percentOf(wanted)} percent."
            else "I asked for ${percent ?: percentOf(wanted)} percent, but the volume is at ${percentOf(level())} percent. Android may be limiting it."
    }

    private fun search(command: MediaCommand.Search): String {
        val query = command.query
        fun canSearch(player: MediaController) = (player.playbackState?.actions ?: 0) and PlaybackState.ACTION_PLAY_FROM_SEARCH != 0L
        val player = spotify()?.takeIf(::canSearch) ?: if (command.onSpotify || spotify() != null) null else current()?.takeIf(::canSearch)
        val name = player?.app ?: "Spotify"
        val start = player?.appFirst ?: name
        fun target() = player?.takeIf { it.packageName != SPOTIFY } ?: spotify()  // Spotify's session can be new after it opens
        val old = target()
        val before = old?.track
        val wasOn = old?.started == true
        val noise = audio.isMusicActive
        if (player != null) player.transportControls.playFromSearch(query, null) else openSpotify(query)?.let { return it }

        if (!access) return when {
            !noise && seen(6000) { audio.isMusicActive } -> "I asked Spotify for \"$query\" and something started playing. $CANT_SEE $FREE"
            else -> "I asked Spotify for \"$query\", but I can't tell whether it's playing. $CANT_SEE"
        }
        val changed = seen(7000) { target()?.let { it.started && it.track != null && it.track != before } == true }
        val now = target()
        if (now?.started != true) return "I asked $name for \"$query\", but it hasn't started playing."
        val track = now.track ?: return "$start is playing, but it doesn't say what." + others(now)
        val right = looksLike(query, track.title, track.artist)
        if (!changed && wasOn && !right) return "I asked $name for \"$query\", but it's still playing $track."
        return "$start is playing $track." + (if (right || name != "Spotify") "" else " That may not be exactly what you asked for. $FREE") + others(now)
    }

    /** Asks the Spotify app to open and play [query]. Returns why it couldn't, or null. */
    private fun openSpotify(query: String): String? {
        try { context.packageManager.getApplicationInfo(SPOTIFY, 0) } catch (_: PackageManager.NameNotFoundException) {
            return "Spotify isn't installed on this phone, so I can't play \"$query\"."
        }
        // Android silently ignores apps that open others from the background.
        if (!(context.applicationContext as MollyApp).onScreen) return "I can't open Spotify while Molly isn't on the screen, so nothing was played. Open Molly and ask again" +
            if (access && spotify() != null) "." else if (access) ", or start Spotify first." else ". With music access on in Molly's settings, I may be able to ask Spotify directly while it's running."
        return try {
            context.startActivity(Intent(MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH).setPackage(SPOTIFY).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                .putExtra(MediaStore.EXTRA_MEDIA_FOCUS, "vnd.android.cursor.item/*").putExtra(SearchManager.QUERY, query))
            null
        } catch (_: ActivityNotFoundException) { "This version of Spotify doesn't accept searches from other apps." }
        catch (_: SecurityException) { "Spotify didn't let me send it a search." }
    }

    private companion object {
        const val NOTHING = "I can't see anything playing on this phone."
        const val CANT_SEE = "To let me see which song is playing, turn on music access in Molly's settings."
        const val UNCLEAR = "More than one app is playing, and I can't tell which one you mean, so I haven't changed anything."
        const val FREE = "Spotify Free may play something similar instead."
    }
}

@Composable
fun MediaSettings(app: MollyApp) {
    val media = app.media
    var access by remember { mutableStateOf(media.access) }
    LifecycleResumeEffect(Unit) { access = media.access; onPauseOrDispose { } }  // it changes in Android's settings, not here
    Text("Music", style = MaterialTheme.typography.titleMedium)
    Quiet("Say \"pause the music\", \"next song\", \"volume to 30 percent\" or \"play Blinding Lights on Spotify\". There's nothing to sign in to. What plays depends on your Spotify plan.")
    Text(if (access) "Music access is on" else "Music access is off")
    Quiet(if (access) "Molly can see what is playing and control that app. You can turn this off at any time."
        else "Optional. Without it Molly can still press play, pause and skip, but can't see which song is playing or check that the right one started.")
    Quiet("Android has no separate permission for this. It calls it notification access, and it's powerful: an app that has it can read and dismiss all your " +
        "notifications, including messages and sign-in codes. Molly uses it only to find the app playing music. She doesn't read, keep or send any notification. Song names in her replies stay in your chat, which your paired computer also gets.")
    Column(verticalArrangement = Arrangement.spacedBy(4.dp), modifier = Modifier.fillMaxWidth()) {
        OutlinedButton({
            val page = Intent(Settings.ACTION_NOTIFICATION_LISTENER_DETAIL_SETTINGS)
                .putExtra(Settings.EXTRA_NOTIFICATION_LISTENER_COMPONENT_NAME, ComponentName(app, MediaAccess::class.java).flattenToString())
            try { app.startActivity(page.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
            catch (_: ActivityNotFoundException) { app.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
        }) { Text("Open notification access settings") }
        if (!access) Quiet("If Android says the setting is restricted, open Molly's App info, press the three dots, choose Allow restricted settings, then try again.")
    }
}
