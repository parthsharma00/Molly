package app.molly

import app.molly.MediaCommand.*
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaTest {
    private fun check(expected: MediaCommand?, vararg said: String, playing: Boolean = false) {
        val wrong = said.associateWith { mediaCommand(it, playing) }.filterValues { it != expected }
        assertTrue("Expected $expected, got $wrong", wrong.isEmpty())
    }
    private fun song(query: String, vararg said: String, onSpotify: Boolean = false) = check(Search(query, onSpotify), *said)

    @Test fun buttons() {
        check(Play, "play", "Play music.", "play some music", "play the music please", "resume the music", "continue playing", "unpause the music", "hey Molly, play music", "play something on Spotify", "play Spotify")
        check(Pause, "pause the music", "Pause music", "can you pause the song?", "stop the music", "stop playing", "pause Spotify", "turn off the music", "turn the music off", "stop playing music")
        check(Next, "next song", "next track", "skip this song", "play the next song", "skip to the next track", "Skip song!")
        check(Previous, "previous song", "go back a song", "play the previous track")
        check(Playing, "what's playing", "What\u2019s playing right now?", "whats playing", "what is playing on Spotify", "what song is this", "what's this song called?", "who sings this", "which song is playing", "what am I listening to")
    }

    @Test fun volume() {
        check(Louder, "volume up", "turn the volume up", "turn up the music", "increase the volume", "turn the music up")
        check(Quieter, "volume down", "turn down the volume", "turn the music down", "lower the volume please")
        check(Volume(30), "volume 30", "set the volume to 30%", "volume to 30 percent", "turn the volume down to 30", "set volume to thirty percent", "set the Spotify volume to 30 per cent")
        check(Volume(0), "volume to 0")
        check(Volume(50), "volume to half")
        check(Volume(100), "turn the volume up to max", "volume 100%")
        check(Volume(300), "volume 300")
        check(null, "volume of a sphere", "volume up 20", "volume", "what is volume", "volume 2 of the book", "the volume of sales went up", "turn up at 5")
    }

    @Test fun shortWordsNeedMusic() {
        val words = mapOf(Pause to listOf("pause", "Pause.", "pause it"), Next to listOf("next", "skip", "skip this one"), Previous to listOf("previous"),
            Louder to listOf("louder", "turn it up"), Quieter to listOf("quieter", "turn it down"))
        for ((command, said) in words) {
            check(command, *said.toTypedArray(), playing = true)
            check(null, *said.toTypedArray())
        }
    }

    /** "stop" and "resume" alone are Molly's own, music or not. */
    @Test fun stopStaysMollys() {
        for (word in listOf("stop", "Stop!", "stop it", "stop everything", "halt", "cancel everything")) {
            assertTrue(isStop(word)); check(null, word, playing = true); check(null, word)
        }
        for (word in listOf("resume", "resume everything")) { assertTrue(isResume(word)); check(null, word, playing = true) }
        for (word in listOf("stop the music", "stop playing")) assertFalse(isStop(word))
        assertFalse(isResume("resume the music"))
    }

    @Test fun songs() {
        song("Blinding Lights", "play Blinding Lights", "Play Blinding Lights.", "hey Molly, can you play Blinding Lights please?", "play the song Blinding Lights", "play \"Blinding Lights\"")
        song("Blinding Lights by The Weeknd", "play Blinding Lights by The Weeknd")
        song("Blinding Lights", "play Blinding Lights on Spotify", "play Blinding Lights on spotify please", onSpotify = true)
        song("some jazz", "play some jazz", "play me some jazz", "play some jazz for me")
        song("As It Was by Harry Styles", "play As It Was by Harry Styles")
        song("With or Without You", "play With or Without You")
        song("Around the World by Daft Punk", "play Around the World by Daft Punk")
        song("Hide and Seek by Imogen Heap", "play Hide and Seek by Imogen Heap")
        song("Can You Feel the Love Tonight", "play Can You Feel the Love Tonight")
        for (title in listOf("That's Not My Name", "This Is America", "It's My Life", "Is This Love", "Against All Odds", "With a Little Help from My Friends", "Dirty Diana",
            "Are You Gonna Be My Girl", "As the World Falls Down", "When I Was Your Man", "Wicked Game", "The Name of the Game", "Down Under", "Back in Black", "Nice for What")) song(title, "play $title")
        song("99 Problems", "play 99 Problems")
        song("piano music", "play piano music")
        song("Me and Mrs Jones", "play Me and Mrs Jones")
        song("song 2 by Blur", "play song 2 by Blur")
        song("my workout playlist", "play my workout playlist")
        song("Tum Hi Ho", "play Tum Hi Ho")
        song("chess", "play chess on Spotify", onSpotify = true)
    }

    @Test fun ordinaryTalkIsNotMusic() = check(null,
        "", "!?", "play it", "unpause", "let's play a game", "play a game", "play a game with me", "play the game", "play a word game", "play games", "play chess", "can you play chess?", "play chess with me",
        "play 20 questions", "play twenty questions with me", "play tic-tac-toe", "play hide and seek", "play trivia", "play football tomorrow", "play cricket at 5", "play the piano", "play guitar better",
        "play as a game master", "play as an interviewer", "play the role of an interviewer and ask me questions", "play devil's advocate", "play dumb", "play dead", "play it safe", "play it cool", "play it by ear",
        "play along", "play around with the idea", "play with me", "play with the settings", "play against me", "play store", "play is important for children", "play that", "play this", "play that again", "play is a verb",
        "play a game where I guess the song", "play video games", "play Stranger Things on Netflix", "play lofi on YouTube", "play music on my laptop",
        "play music at 7am", "play some jazz in 10 minutes", "play jazz for 30 minutes", "play the news every morning", "play some music and remind me to call mum",
        "how do I play the guitar", "what is a good song to play", "who wrote the play Hamlet", "I want to play tennis", "what should I play next", "did you play music", "playing music helps me study", "playlist ideas",
        "how do I pause a download", "pause my subscription", "stop smoking", "skip lunch", "skip to the end of the story", "next week", "next friday", "what's next", "previous answer",
        "what's playing at the cinema", "who's playing tonight", "what is this", "what is music", "why does music make us happy", "music", "spotify", "what is spotify",
        "tell me about Spotify", "remind me to play Blinding Lights", "add task play the piano", "add a task to pause the music", "turn off the lights", "turn up the heating", "continue", "start", "start the essay", "resume writing tips",
        "play " + "very ".repeat(12) + "long")

    /** Nothing that Molly already understands is taken away from her. */
    @Test fun otherCommandsStay() {
        for (text in listOf("list my tasks", "what's on today", "add task buy milk", "remind me to play tennis tomorrow at 5pm", "help", "what time is it", "search history for music", "forget that I play guitar"))
            for (playing in listOf(true, false)) check(null, text, playing = playing)
    }

    @Test fun theRightSong() {
        assertTrue(looksLike("Blinding Lights by The Weeknd", "Blinding Lights", "The Weeknd"))
        assertTrue(looksLike("the weeknd", "Starboy", "The Weeknd"))
        assertTrue(looksLike("songs by Drake", "One Dance", "Drake"))
        assertFalse(looksLike("Blinding Lights by The Weeknd", "Starboy", "The Weeknd"))
        assertFalse(looksLike("Blinding Lights", "The Hills", "Someone"))
        assertFalse(looksLike("songs by Drake", "Hello", "Adele"))
    }
}
