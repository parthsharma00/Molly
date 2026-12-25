package app.molly

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.LocalDateTime

/** Replays whole conversations as the Windows app understands them, from shared/conversation-cases.json. */
class ConversationCasesTest {
    private val cases = JSONObject(File(System.getProperty("shared"), "conversation-cases.json").readText())
    private val now = LocalDateTime.parse(cases.getString("now"))

    private fun JSONArray.arrays() = List(length()) { getJSONArray(it) }
    private fun JSONObject.strings() = keys().asSequence().associateWith { getString(it) }

    @Test fun conversationsMatchWindows() {
        val wrong = mutableListOf<String>()
        var turns = 0
        for (conversation in cases.getJSONArray("conversations").objects()) {
            var saved: String? = null
            for (turn in conversation.getJSONArray("turns").objects()) {
                turns++
                val text = turn.getString("text")
                val state = ConversationState.load(saved)  // saved and read back every time, as after a restart
                val u = understand(text, state, conversation.getBoolean("paired"), now)
                val calls = turn.getJSONArray("calls").objects().map { c ->
                    Call(c.getString("name"), emptyMap(), c.getBoolean("ok"), "done",
                        c.optJSONObject("entity")?.let { Entity(it.getString("kind"), it.getString("id"), it.getString("title")) })
                }
                settle(state, u, text, calls)
                saved = state.dump()
                val e = turn.getJSONObject("expect")
                val expected = listOf(e.getString("kind"), e.getString("text"), e.stringOrNull("tool"), e.getJSONObject("args").strings(),
                    e.stringOrNull("reply"), e.stringOrNull("topic"), e.stringOrNull("pending"),
                    e.getJSONArray("more").arrays().map { it.getString(0) to it.getJSONObject(1).strings() })
                val got = listOf(u.kind, u.text, u.route?.tool, u.route?.args ?: emptyMap<String, String>(), u.route?.reply, state.topic, state.pendingAction,
                    u.more.map { it.tool to it.args })
                if (expected != got) wrong.add("${conversation.getString("name")} / '$text'\n  expected $expected\n  got      $got")
            }
        }
        assertTrue(turns > 50)
        assertEquals(wrong.joinToString("\n"), 0, wrong.size)
    }

    @Test fun namesMatchWindows() {
        for (case in cases.getJSONArray("names").arrays())
            assertEquals(case.getString(0), if (case.isNull(1)) null else case.getString(1), findName(joinSpelling(case.getString(0)), "claude_code")?.app?.id)
    }

    @Test fun aModelsDatesAreCheckedTheSameWay() {
        for (case in cases.getJSONArray("times").arrays()) {
            val got = try { usersTime(case.getString(0), case.getString(1), now) } catch (e: ToolError) { null }
            assertEquals("${case.getString(0)} for '${case.getString(1)}'", if (case.isNull(2)) null else case.getString(2), got)
        }
    }

    @Test fun claimsMatchWindows() {
        for (case in cases.getJSONArray("claims").arrays()) {
            val done = case.getJSONArray(1).let { a -> List(a.length()) { a.getString(it) }.toSet() }
            assertEquals("${case.getString(0)} $done", case.getBoolean(2), claimsAction(case.getString(0), done))
        }
    }

    @Test fun onlyTheUsersOwnWordsAllowRemoving() {
        for (case in cases.getJSONArray("removals").arrays()) assertEquals(case.getString(0), case.getBoolean(1), REMOVE.containsMatchIn(case.getString(0)))
    }
}
