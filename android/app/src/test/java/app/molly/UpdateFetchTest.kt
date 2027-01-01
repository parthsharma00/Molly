package app.molly

import android.content.pm.PackageInstaller
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException

/** Fetching an update in pieces over a connection that misbehaves, and what each install result means. */
class UpdateFetchTest {
    @get:Rule val folder = TemporaryFolder()
    private val data = ByteArray(10_000) { (it * 31 % 251).toByte() }
    private val file by lazy { File(folder.root, "molly.apk") }
    private val asked = mutableListOf<Long>()

    private fun pieceAt(offset: Long) = data.copyOfRange(offset.toInt(), minOf(offset.toInt() + 1500, data.size))
    private suspend fun fetch(progress: (Float) -> Unit = {}, piece: suspend (Long) -> ByteArray = ::pieceAt) =
        fetchPieces(size = data.size.toLong(), to = file, piece = { asked += it; piece(it) }, pauseMs = 1, progress = progress)
    private fun expected() = File(folder.root, "whole").apply { writeBytes(data) }.let(::sha256)

    private inline fun <reified T : Throwable> fails(crossinline block: suspend () -> Unit): T = runBlocking {
        try { block() } catch (e: Throwable) { if (e is T) return@runBlocking e else throw e }
        throw AssertionError("Expected ${T::class.simpleName}")
    }

    @Test fun theWholeFileArrives() = runBlocking {
        val parts = mutableListOf<Float>()
        fetch({ parts += it })
        assertArrayEquals(data, file.readBytes())
        assertEquals(expected(), sha256(file))
        assertEquals(1f, parts.last(), 0f)
        assertEquals(parts.sorted(), parts)
    }

    @Test fun theHashIsSha256() {
        file.writeText("abc")
        assertEquals("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", sha256(file))
    }

    @Test fun aCutOffDownloadCarriesOnWhereItStopped() {
        fails<IOException> { fetch { if (it >= 4500) throw IOException("gone") else pieceAt(it) } }
        assertEquals(4500L, file.length())
        asked.clear()
        runBlocking { fetch() }
        assertEquals(4500L, asked.first())
        assertEquals(expected(), sha256(file))
    }

    @Test fun aDroppedPieceIsAskedForAgain() = runBlocking {
        var drops = 3
        fetch { if (it == 3000L && drops-- > 0) throw IOException("dropped"); pieceAt(it) }
        assertEquals(4, asked.count { it == 3000L })
        assertArrayEquals(data, file.readBytes())
    }

    @Test fun triesAreCountedPerPiece() = runBlocking {
        val seen = mutableMapOf<Long, Int>()
        fetch { val n = seen.merge(it, 1, Int::plus)!!; if (n < 4) throw IOException("dropped"); pieceAt(it) }
        assertArrayEquals(data, file.readBytes())
    }

    @Test fun itGivesUpAfterFourTriesAndKeepsWhatItHas() {
        assertEquals("gone", fails<IOException> { fetch { if (it == 1500L) throw IOException("gone"); pieceAt(it) } }.message)
        assertEquals(4, asked.count { it == 1500L })
        assertEquals(1500L, file.length())
    }

    @Test fun aRefusalIsNotRetried() {
        assertEquals(410, fails<LinkRefused> { fetch { if (it > 0) throw LinkRefused(410, "Replaced"); pieceAt(it) } }.code)
        assertEquals(listOf(0L, 1500L), asked)
    }

    @Test fun cancellingStopsItAtOnce() = runBlocking {
        val waiting = CompletableDeferred<Unit>()
        var ended: Throwable? = null
        val job = launch {
            try { fetch { if (it == 1500L) { waiting.complete(Unit); awaitCancellation() }; pieceAt(it) } } catch (e: Throwable) { ended = e; throw e }
        }
        waiting.await()
        job.cancelAndJoin()
        assertTrue("$ended", ended is CancellationException)
        assertEquals(listOf(0L, 1500L), asked)
    }

    @Test fun anEmptyPieceIsAnError() {
        fails<IOException> { fetch { ByteArray(0) } }
        assertEquals(0L, file.length())
    }

    @Test fun aPieceLongerThanTheFileIsAnError() {
        fails<IOException> { fetch { if (it < 9000) pieceAt(it) else ByteArray(1001) } }
        assertEquals(9000L, file.length())  // nothing past the end was written
    }

    @Test fun aLongerLeftoverIsStartedOver() = runBlocking {
        file.writeBytes(ByteArray(data.size + 1))
        fetch()
        assertEquals(0L, asked.first())
        assertArrayEquals(data, file.readBytes())
    }

    // What Windows offers
    private val hash = "a".repeat(64)
    private fun about(code: Any = 12, size: Any = 100, sha: Any = hash) =
        JSONObject().put("code", code).put("version", "0.2").put("size", size).put("sha256", sha)

    @Test fun onlyNewerVersionsAreOffered() {
        assertEquals(NewApp(12, "0.2", 100, hash), NewApp.from(about(), 11))
        assertNull(NewApp.from(about(), 12))
        assertNull(NewApp.from(about(), 13))
    }

    @Test fun malformedOffersAreIgnored() {
        assertNull(NewApp.from(null, 1))
        assertNull(NewApp.from(JSONObject(), 1))
        assertNull(NewApp.from(about(code = "new"), 1))
        assertNull(NewApp.from(about(size = 0), 1))
        assertNull(NewApp.from(about(size = -5), 1))
        assertNull(NewApp.from(about(sha = "abc"), 1))
    }

    // What Android's installer answers
    private val failures = mapOf(
        "FAILURE" to PackageInstaller.STATUS_FAILURE, "BLOCKED" to PackageInstaller.STATUS_FAILURE_BLOCKED,
        "ABORTED" to PackageInstaller.STATUS_FAILURE_ABORTED, "INVALID" to PackageInstaller.STATUS_FAILURE_INVALID,
        "CONFLICT" to PackageInstaller.STATUS_FAILURE_CONFLICT, "STORAGE" to PackageInstaller.STATUS_FAILURE_STORAGE,
        "INCOMPATIBLE" to PackageInstaller.STATUS_FAILURE_INCOMPATIBLE, "TIMEOUT" to PackageInstaller.STATUS_FAILURE_TIMEOUT)

    @Test fun everyFailureIsExplained() {
        for ((name, status) in failures) assertTrue(name, explain(status).length > 15 && !explain(status).contains("STATUS"))
        val specific = failures - "FAILURE" - "TIMEOUT"
        assertEquals("each says something different", specific.size, specific.values.map(::explain).toSet().size)
        assertTrue(explain(-99).isNotBlank())
    }

    @Test fun onlyABlockedOrUnexplainedFailureOpensTheSystemInstaller() {
        for ((name, status) in failures) assertEquals(name, name == "FAILURE" || name == "BLOCKED", useSystemInstaller(status))
        assertFalse(useSystemInstaller(PackageInstaller.STATUS_SUCCESS))
        assertFalse(useSystemInstaller(PackageInstaller.STATUS_PENDING_USER_ACTION))
    }
}
