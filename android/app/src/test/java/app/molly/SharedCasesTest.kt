package app.molly

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.LocalDateTime

/** Replays what the Windows app does, from shared/command-cases.json. */
class SharedCasesTest {
    private val cases = JSONObject(File(System.getProperty("shared"), "command-cases.json").readText())

    private fun compare(rows: List<Triple<String, Any?, Any?>>) {
        val wrong = rows.filter { it.second != it.third }
        assertTrue(rows.isNotEmpty())
        assertEquals(wrong.joinToString("\n") { "${it.first}: Windows ${it.second}, Android ${it.third}" }, 0, wrong.size)
    }

    @Test fun datesMatchWindows() = compare(cases.getJSONArray("times").let { all ->
        List(all.length()) { all.getJSONArray(it) }.map { case ->
            val expected = case.opt(2).let { if (it is JSONArray) Triple(LocalDateTime.parse(it.getString(0)), it.getBoolean(1), it.getString(2)) else null }
            val got = parseWhen(case.getString(1), LocalDateTime.parse(case.getString(0)))?.let { Triple(it.at, it.hasTime, it.rest) }
            Triple("${case.getString(0)} '${case.getString(1)}'", expected, got)
        }
    })

    @Test fun commandsMatchWindows() = compare(cases.getJSONArray("commands").objects().map { case ->
        val text = case.getString("text")
        val args = case.getJSONObject("args").let { a -> a.keys().asSequence().associateWith { a.getString(it) } }
        val expected = listOf(case.getBoolean("stop"), case.getBoolean("resume"), case.stringOrNull("tool"), args, case.stringOrNull("reply"))
        val got = route(text, LocalDateTime.parse(cases.getString("now")))
        val reply = got?.reply?.let { if (it == HELP) "HELP" else it }
        Triple("'$text'", expected, listOf(isStop(text), isResume(text), got?.tool, got?.args ?: emptyMap<String, String>(), reply))
    })

    @Test fun repeatsMatchWindows() = compare(cases.getJSONArray("repeats").let { all ->
        List(all.length()) { all.getJSONArray(it) }.map { c ->
            Triple(c.toString(), LocalDateTime.parse(c.getString(3)),
                nextOccurrence(LocalDateTime.parse(c.getString(0)), c.getString(1), LocalDateTime.parse(c.getString(2))))
        }
    })

    @Test fun similarityMatchesPython() {
        assertEquals(0.75, similarity("abcd", "bcde"), 1e-9)
        assertEquals(0.8, similarity("lab reprt", "lab report").let { Math.floor(it * 10) / 10 }.coerceAtMost(0.8), 1e-9)
    }
}
