package app.molly

import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import kotlinx.coroutines.flow.MutableStateFlow
import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.util.UUID

typealias Row = Map<String, String?>

/** Record kinds and their fields. The names are the sync format, shared with molly/store.py. */
val ENTITIES = mapOf(
    "task" to listOf("title", "notes", "status", "due", "completed_at", "source", "source_ref", "source_time"),
    "reminder" to listOf("text", "due_at", "repeat", "status", "fired_at", "task_id", "source", "source_ref", "source_time"),
    "conversation" to listOf("title"),
    "message" to listOf("conversation_id", "role", "text", "source"),
    "memory" to listOf("text", "source"),
    "activity" to listOf("kind", "summary", "detail", "status"),
    "job" to listOf("request", "conversation_id", "message_id", "status", "claimed_by", "claimed_at", "finished_at", "result"),
    "conflict" to listOf("record_entity", "record_id", "label", "fields", "kept_device", "other_device", "status"),
)
private val COMMON = listOf("id", "created_at", "updated_at", "deleted_at", "device_id")
private val DEFAULTS = mapOf(
    "task" to mapOf("notes" to "", "status" to "open", "source" to "manual"),
    "reminder" to mapOf("status" to "pending", "source" to "manual"),
    "conversation" to mapOf("title" to ""), "message" to mapOf("source" to "typed"), "memory" to mapOf("source" to "typed"),
    "activity" to mapOf("detail" to "", "status" to "ok"), "job" to mapOf("status" to "waiting", "result" to ""),
    "conflict" to mapOf("status" to "open"),
)

fun Row.text(key: String): String = this[key] ?: ""

/** Everything Molly knows on this phone. It works alone; sync only exchanges changes with Windows. */
class Store(context: Context, name: String = "molly.db") {
    private val helper = object : SQLiteOpenHelper(context, name, null, 1) {
        override fun onConfigure(db: SQLiteDatabase) { db.enableWriteAheadLogging() }
        override fun onCreate(db: SQLiteDatabase) {
            for ((entity, fields) in ENTITIES)
                db.execSQL("CREATE TABLE $entity (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, " +
                    "deleted_at TEXT, device_id TEXT NOT NULL, ${fields.joinToString { "$it TEXT" }})")
            db.execSQL("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            // seq is the push cursor. agreed holds each record as both devices last had it, for merging.
            db.execSQL("CREATE TABLE changes (seq INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT NOT NULL, entity_id TEXT NOT NULL)")
            db.execSQL("CREATE TABLE agreed (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execSQL("CREATE INDEX changes_id ON changes (entity_id)")
            db.execSQL("CREATE INDEX message_order ON message (conversation_id, created_at)")
            db.execSQL("CREATE INDEX reminder_due ON reminder (status, due_at)")
        }
        override fun onUpgrade(db: SQLiteDatabase, old: Int, new: Int) = Unit
    }
    private val db: SQLiteDatabase get() = helper.writableDatabase

    /** Goes up after every change, so screens know to read again. */
    val version = MutableStateFlow(0L)
    val deviceId: String = meta("device_id") ?: "android-${UUID.randomUUID().toString().take(8)}".also { setMeta("device_id", it) }

    fun close() = helper.close()

    fun <T> transaction(work: () -> T): T {
        db.beginTransaction()
        val result = try {
            work().also { db.setTransactionSuccessful() }
        } finally {
            db.endTransaction()
        }
        if (!db.inTransaction()) version.value++
        return result
    }

    fun query(sql: String, vararg args: String): List<Row> = db.rawQuery(sql, args).use { c ->
        List(c.count) { c.moveToNext(); c.columnNames.withIndex().associate { (i, n) -> n to if (c.getType(i) == Cursor.FIELD_TYPE_NULL) null else c.getString(i) } }
    }

    // Settings that stay on this phone
    fun meta(key: String): String? = query("SELECT value FROM meta WHERE key=?", key).firstOrNull()?.get("value")
    fun setMeta(key: String, value: String) = db.execSQL("INSERT OR REPLACE INTO meta VALUES (?,?)", arrayOf(key, value))

    fun removeMeta(key: String) = db.execSQL("DELETE FROM meta WHERE key=?", arrayOf(key))

    // Records
    fun get(entity: String, id: String): Row? = query("SELECT * FROM $entity WHERE id=?", id).firstOrNull()

    fun create(entity: String, vararg values: Pair<String, String?>): Row {
        val now = nowIso()
        val row = DEFAULTS.getValue(entity) + values + mapOf(
            "id" to UUID.randomUUID().toString(), "created_at" to now, "updated_at" to now, "device_id" to deviceId)
        require(ENTITIES.getValue(entity).containsAll(values.map { it.first }))
        transaction { put(entity, row); changed(entity, row.getValue("id")!!) }
        return get(entity, row.getValue("id")!!)!!
    }

    fun update(entity: String, id: String, vararg values: Pair<String, String?>): Row = transaction {
        val old = checkNotNull(get(entity, id))
        // Always later than the version it replaces, even if this phone's clock is behind.
        val stamp = maxOf(nowIso(), iso(Instant.parse(old.getValue("updated_at")).plusMillis(1)))
        put(entity, old + values + mapOf("updated_at" to stamp, "device_id" to deviceId))
        changed(entity, id)
        get(entity, id)!!
    }

    fun delete(entity: String, id: String) = update(entity, id, "deleted_at" to nowIso())
    fun restore(entity: String, id: String) = update(entity, id, "deleted_at" to null)

    private fun put(entity: String, row: Row) {
        val values = ContentValues()
        for (key in COMMON + ENTITIES.getValue(entity)) values.put(key, row[key])
        db.insertWithOnConflict(entity, null, values, SQLiteDatabase.CONFLICT_REPLACE).also { check(it != -1L) }
    }

    private fun changed(entity: String, id: String) = db.execSQL("INSERT INTO changes (entity, entity_id) VALUES (?,?)", arrayOf(entity, id))

    // Reading
    fun tasks(status: String = "open") = query("SELECT * FROM task WHERE deleted_at IS NULL AND status=? ORDER BY " +
        if (status == "done") "completed_at DESC LIMIT 200" else "due IS NULL, due, created_at", status)

    fun setTaskDone(id: String, done: Boolean) =
        update("task", id, "status" to if (done) "done" else "open", "completed_at" to if (done) nowIso() else null)

    fun reminders() = query("SELECT * FROM reminder WHERE deleted_at IS NULL AND status='pending' ORDER BY due_at")

    fun messages(conversation: String, limit: Int = 200) =
        query("SELECT * FROM (SELECT *, rowid r FROM message WHERE conversation_id=? AND deleted_at IS NULL " +
            "ORDER BY created_at DESC, r DESC LIMIT $limit) ORDER BY created_at, r", conversation)

    fun latestConversation(): String? = query("SELECT conversation_id FROM message WHERE deleted_at IS NULL " +
        "ORDER BY created_at DESC LIMIT 1").firstOrNull()?.get("conversation_id")

    fun searchMessages(text: String, limit: Int = 50) = search("message", text, "created_at DESC", limit)
    fun memories(text: String = "") = search("memory", text, "created_at", 1000)
    fun activities(limit: Int = 300) = query("SELECT * FROM activity WHERE deleted_at IS NULL ORDER BY created_at DESC, rowid DESC LIMIT $limit")
    fun conflicts() = query("SELECT * FROM conflict WHERE deleted_at IS NULL AND status='open' ORDER BY created_at DESC")
    fun jobs() = query("SELECT * FROM job WHERE deleted_at IS NULL ORDER BY created_at DESC LIMIT 100")

    /** Rows containing every word, in any order. */
    private fun search(entity: String, text: String, order: String, limit: Int): List<Row> {
        val words = Regex("[\\p{L}\\p{N}]+").findAll(text).map { it.value }.toList()
        if (text.isNotBlank() && words.isEmpty()) return emptyList()
        return query("SELECT * FROM $entity WHERE deleted_at IS NULL ${"AND text LIKE ? ".repeat(words.size)}ORDER BY $order LIMIT $limit",
            *words.map { "%$it%" }.toTypedArray())
    }

    fun log(kind: String, summary: String, detail: String = "", status: String = "ok") =
        create("activity", "kind" to kind, "summary" to summary, "detail" to detail, "status" to status)

    // Sync, following docs/SYNC.md
    private fun cursor(key: String) = meta(key)?.toLong() ?: 0L
    val pulled: Long get() = cursor("pulled")

    fun unsent(): Int = query("SELECT COUNT(DISTINCT entity_id) n FROM changes WHERE seq>?", cursor("pushed").toString()).first().text("n").toInt()

    /** True once Windows has been given this record, so it may already be acting on it. */
    fun delivered(id: String): Boolean = query("SELECT 1 one FROM agreed WHERE id=?", id).isNotEmpty()

    fun outgoing(limit: Int = 300): JSONObject {
        val since = cursor("pushed")
        val rows = query("SELECT * FROM changes WHERE seq>? ORDER BY seq LIMIT ${limit + 1}", since.toString())
        val records = JSONArray()
        for ((entity, id) in rows.take(limit).map { it.text("entity") to it.text("entity_id") }.distinct()) {
            val row = get(entity, id)!!
            val record = JSONObject().put("entity", entity)
            COMMON.forEach { record.put(it, row[it] ?: JSONObject.NULL) }
            val base = query("SELECT data FROM agreed WHERE id=?", id).firstOrNull()?.get("data")
            records.put(record.put("data", data(entity, row)).put("base", base?.let(::JSONObject) ?: JSONObject.NULL))
        }
        return JSONObject().put("format", "molly.sync").put("version", 1).put("device_id", deviceId)
            .put("cursor", rows.take(limit).lastOrNull()?.text("seq")?.toLong() ?: since).put("has_more", rows.size > limit).put("records", records)
    }

    private fun data(entity: String, row: Row) =
        JSONObject().also { d -> ENTITIES.getValue(entity).forEach { d.put(it, row[it] ?: JSONObject.NULL) } }

    /** Saves Windows' answer to [sent]. Records edited here since then are left for the next round. Returns how many changed. */
    fun accept(sent: JSONObject, answer: JSONObject): Int = transaction {
        for (record in sent.getJSONArray("records").objects()) agree(record)
        setMeta("pushed", sent.getLong("cursor").toString())
        require(answer.getString("format") == "molly.sync" && answer.getInt("version") == 1) { "Windows uses a different sync version. Update both apps." }
        var applied = 0
        for (record in answer.getJSONArray("records").objects()) {
            val entity = record.getString("entity")
            val fields = ENTITIES[entity] ?: continue
            val id = record.getString("id")
            if (query("SELECT 1 one FROM changes WHERE entity_id=? AND seq>? LIMIT 1", id, sent.getLong("cursor").toString()).isNotEmpty()) continue
            val data = record.getJSONObject("data")
            val row = COMMON.associateWith { record.stringOrNull(it) } + fields.associateWith { data.stringOrNull(it) }
            val old = get(entity, id)
            if (old == null || row.any { old[it.key] != it.value }) { put(entity, row); applied++ }
            agree(record)
        }
        setMeta("pulled", answer.getLong("cursor").toString())
        applied
    }

    private fun agree(record: JSONObject) {
        val data = JSONObject(record.getJSONObject("data").toString()).put("deleted_at", record.opt("deleted_at") ?: JSONObject.NULL)
        db.execSQL("INSERT OR REPLACE INTO agreed VALUES (?,?)", arrayOf(record.getString("id"), data.toString()))
    }

    /** After pairing with a different computer, everything is exchanged again from the start. */
    fun forgetSync() = transaction {
        db.execSQL("DELETE FROM agreed")
        setMeta("pulled", "0")
        setMeta("pushed", "0")
    }

    fun resolveConflict(id: String, useOther: Boolean) = transaction {
        val conflict = get("conflict", id)!!
        if (useOther) {
            val fields = JSONObject(conflict.text("fields"))
            val values = fields.keys().asSequence().map { it to fields.getJSONObject(it).stringOrNull("other") }.toList()
            update(conflict.text("record_entity"), conflict.text("record_id"), *values.toTypedArray())
        }
        update("conflict", id, "status" to "resolved")
    }
}

fun JSONArray.objects(): List<JSONObject> = List(length()) { getJSONObject(it) }
fun JSONObject.stringOrNull(key: String): String? = if (isNull(key)) null else getString(key)
