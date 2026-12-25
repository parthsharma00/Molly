package app.molly

import android.content.Context
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import java.time.Instant

/** Storage, actions, stopping, reminders and the phone's half of the sync rules, on Android's own SQLite. */
class CoreTest {
    private val context: Context = InstrumentationRegistry.getInstrumentation().targetContext
    private lateinit var store: Store
    private lateinit var actions: Actions
    private lateinit var control: Control

    @Before fun open() { context.deleteDatabase("test.db"); start() }
    @After fun close() { store.close(); context.deleteDatabase("test.db") }
    private fun start() { store = Store(context, "test.db"); actions = Actions(store); control = Control(store) }
    private fun act(tool: String, vararg args: Pair<String, String>) = actions.run(tool, args.toMap(), control.token(), "typed")

    /** What Windows would send back for one record. */
    private fun answer(cursor: Long, vararg records: JSONObject) = JSONObject().put("format", "molly.sync").put("version", 1)
        .put("device_id", "windows-x").put("cursor", cursor).put("has_more", false).put("records", JSONArray(records.toList()))
    private fun edited(record: JSONObject, vararg data: Pair<String, Any?>) = JSONObject(record.toString()).also { r ->
        r.remove("base"); r.put("device_id", "windows-x"); r.put("updated_at", iso(Instant.now().plusSeconds(5)))
        data.forEach { r.getJSONObject("data").put(it.first, it.second ?: JSONObject.NULL) }
    }

    @Test fun offlineWorkSurvivesARestart() {
        assertTrue(act("add_task", "title" to "Finish lab report", "when" to "tomorrow at 5pm").ok)
        assertTrue(act("set_reminder", "text" to "Call mum", "when" to "in 20 minutes").ok)
        assertTrue(act("remember", "fact" to "My studio group meets on Tuesdays").ok)
        assertTrue(act("complete_task", "title" to "lab report").ok)
        val device = store.deviceId
        store.close(); start()
        assertEquals(device, store.deviceId)
        assertEquals("Finish lab report", store.tasks("done").single()["title"])
        assertEquals(1, store.reminders().size)
        assertEquals(1, store.memories("group TUESDAYS").size)
        assertEquals(0, store.memories("group fridays").size)
        assertEquals(0, store.memories("%").size)
        assertEquals(4, store.activities().size)
    }

    @Test fun aCorrectionChangesTheSameRecord() {
        act("add_task", "title" to "Lab report", "when" to "tomorrow at 5pm")
        val task = store.tasks().single()
        val changed = act("update_task", "title" to task.text("id"), "when" to "friday", "new_title" to "Physics lab report")
        assertTrue(changed.message, changed.ok)
        assertEquals(task["id"], changed.entity!!.id)
        val now = store.tasks().single()
        assertEquals("Physics lab report", now["title"])
        assertEquals(17, local(now.text("due")).hour)  // a new day keeps the old time
        assertEquals(java.time.DayOfWeek.FRIDAY, local(now.text("due")).dayOfWeek)
        assertTrue(act("task_status", "title" to "physics").message.endsWith("is still open."))

        act("set_reminder", "text" to "Call mum", "when" to "tomorrow at 9am")
        assertTrue(act("update_reminder", "text" to "mum", "when" to "in 3 days").ok)
        val reminder = store.reminders().single()
        assertEquals(9, local(reminder.text("due_at")).hour)
        assertEquals(java.time.LocalDate.now().plusDays(3), local(reminder.text("due_at")).toLocalDate())
    }

    /** The same conversations as the unit test, with the regular expressions this device really has. */
    @Test fun conversationsAreUnderstoodOnThisDevice() {
        val cases = JSONObject(InstrumentationRegistry.getInstrumentation().context.assets.open("conversation-cases.json").bufferedReader().readText())
        val now = java.time.LocalDateTime.parse(cases.getString("now"))
        for (conversation in cases.getJSONArray("conversations").objects()) {
            var saved: String? = null
            for (turn in conversation.getJSONArray("turns").objects()) {
                val text = turn.getString("text")
                val state = ConversationState.load(saved)
                val u = understand(text, state, conversation.getBoolean("paired"), now)
                settle(state, u, text, turn.getJSONArray("calls").objects().map { c ->
                    Call(c.getString("name"), emptyMap(), c.getBoolean("ok"), "done",
                        c.optJSONObject("entity")?.let { Entity(it.getString("kind"), it.getString("id"), it.getString("title")) })
                })
                saved = state.dump()
                val e = turn.getJSONObject("expect")
                assertEquals(text, listOf(e.getString("kind"), e.getString("text"), e.stringOrNull("tool"), e.stringOrNull("reply"), e.stringOrNull("topic")),
                    listOf(u.kind, u.text, u.route?.tool, u.route?.reply, state.topic))
            }
        }
        for (case in cases.getJSONArray("claims").let { a -> List(a.length()) { a.getJSONArray(it) } })
            assertEquals(case.getString(0), case.getBoolean(2), claimsAction(case.getString(0), case.getJSONArray(1).let { d -> List(d.length()) { d.getString(it) }.toSet() }))
    }

    @Test fun neverGuessesBetweenTasks() {
        act("add_task", "title" to "Email Sam"); act("add_task", "title" to "Email Priya")
        val result = act("delete_task", "title" to "email")
        assertFalse(result.ok)
        assertTrue(result.message, "More than one" in result.message)
        assertEquals(2, store.tasks().size)
        assertTrue(act("complete_task", "title" to "emial priya").ok)  // a small typo is fine
    }

    @Test fun pauseBlocksCommandsAndLasts() {
        val before = control.token()
        control.pause()
        assertThrows(Stopped::class.java) { act("add_task", "title" to "No") }
        store.close(); start()
        assertTrue(control.paused.value)
        control.resume()
        assertTrue(before.cancelled)
        assertTrue(act("add_task", "title" to "Yes").ok)
        val token = control.token()
        control.interrupt()
        assertThrows(Stopped::class.java) { actions.run("add_task", mapOf("title" to "Late"), token, "typed") }
        assertEquals("Yes", store.tasks().single()["title"])
    }

    @Test fun remindersFireOnceAndRepeat() {
        val reminders = Reminders(context, store, control)
        val past = iso(Instant.now().minusSeconds(5))
        val once = store.create("reminder", "text" to "Once", "due_at" to past).text("id")
        val daily = store.create("reminder", "text" to "Daily", "due_at" to past, "repeat" to "daily").text("id")
        control.pause()
        assertEquals(0, reminders.run())
        control.resume()
        assertEquals(2, reminders.run())
        assertEquals(0, reminders.run())
        assertEquals("fired", store.get("reminder", once)!!["status"])
        assertEquals("pending", store.get("reminder", daily)!!["status"])
        assertTrue(store.get("reminder", daily)!!.text("due_at") > nowIso())
    }

    @Test fun syncSendsOnceAndKeepsWhatBothAgreed() {
        act("add_task", "title" to "Pay rent")
        val sent = store.outgoing()
        val task = sent.getJSONArray("records").objects().first { it["entity"] == "task" }
        assertTrue(task.isNull("base"))
        // Windows completed it, and the answer arrives after the phone added a note.
        val id = task.getString("id")
        store.update("task", id, "notes" to "by transfer")
        store.accept(sent, answer(7, edited(task, "status" to "done")))
        assertEquals("open", store.get("task", id)!!["status"])  // not overwritten while the note is unsent
        val second = store.outgoing().getJSONArray("records").objects().single()
        assertEquals("", second.getJSONObject("base").getString("notes"))
        assertEquals("by transfer", second.getJSONObject("data").getString("notes"))
        // The merged version comes back and is taken without being sent again.
        val sentAgain = store.outgoing()
        assertEquals(1, store.accept(sentAgain, answer(9, edited(second, "status" to "done"))))
        assertEquals("done", store.get("task", id)!!["status"])
        assertEquals("by transfer", store.get("task", id)!!["notes"])
        assertEquals(0, store.unsent())
        assertEquals(9, store.pulled)
        assertEquals(0, store.outgoing().getJSONArray("records").length())
    }

    @Test fun longHistoriesGoInParts() {
        repeat(7) { store.create("memory", "text" to "fact $it") }
        val first = store.outgoing(5)
        assertTrue(first.getBoolean("has_more"))
        store.accept(first, answer(0))
        assertEquals(2, store.unsent())
        assertFalse(store.outgoing(5).getBoolean("has_more"))
    }

    @Test fun aBadAnswerChangesNothing() {
        act("add_task", "title" to "Keep me")
        val sent = store.outgoing()
        val task = sent.getJSONArray("records").objects().first()
        val broken = JSONObject(task.toString()).apply { remove("data") }
        assertThrows(org.json.JSONException::class.java) { store.accept(sent, answer(3, edited(task, "title" to "Changed"), broken)) }
        assertEquals("Keep me", store.tasks().single()["title"])
        assertEquals(2, store.unsent())
    }

    @Test fun conflictsCanTakeTheOtherValue() {
        act("add_task", "title" to "Mine")
        val task = store.tasks().single().text("id")
        val fields = JSONObject().put("title", JSONObject().put("kept", "Mine").put("other", "Theirs")).toString()
        val conflict = store.create("conflict", "record_entity" to "task", "record_id" to task, "label" to "Mine", "fields" to fields, "kept_device" to store.deviceId, "other_device" to "windows-x")
        store.resolveConflict(conflict.text("id"), true)
        assertEquals("Theirs", store.tasks().single()["title"])
        assertTrue(store.conflicts().isEmpty())
    }

    @Test fun pairingLinksAreChecked() {
        val print = "ab".repeat(32)
        assertEquals(listOf("192.168.1.5", "100.70.1.2"), Pairing.parse("molly://pair?h=192.168.1.5,100.70.1.2&p=47821&f=$print&s=abcdefgh123")!!.hosts)
        for (bad in listOf("https://pair?h=a&p=1&f=$print&s=abcdefgh123", "molly://pair?h=a&p=1&f=xyz&s=abcdefgh123", "molly://pair?h=a/b&p=1&f=$print&s=abcdefgh123", "nonsense", "mailto:x"))
            assertNull(bad, try { Pairing.parse(bad) } catch (e: Exception) { fail("$bad: $e"); null })
    }
}
