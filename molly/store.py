"""SQLite storage.

Every synced record has a UUID, UTC timestamps, the device that last wrote it,
and a tombstone instead of a hard delete. Each write also appends to `changes`,
which is the cursor the phone reads from (see sync.py). Imported chats
are deliberately outside ENTITIES, so they never leave this computer.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


# Entity name -> its own columns. These names are also the sync wire format.
ENTITIES: dict[str, tuple[str, ...]] = {
    "task": ("title", "notes", "status", "due", "completed_at",
             "source", "source_ref", "source_time"),
    "reminder": ("text", "due_at", "repeat", "status", "fired_at", "task_id",
                 "source", "source_ref", "source_time"),
    "conversation": ("title",),
    "message": ("conversation_id", "role", "text", "source"),
    "memory": ("text", "source"),
    "activity": ("kind", "summary", "detail", "status"),
    # Work one device asked another to do. Claimed before it starts, so it runs at most once.
    "job": ("request", "conversation_id", "message_id", "status", "claimed_by", "claimed_at",
            "finished_at", "result"),
    # An edit that lost to a different edit of the same field on the other device.
    "conflict": ("record_entity", "record_id", "label", "fields", "kept_device", "other_device", "status"),
}
COMMON = ("id", "created_at", "updated_at", "deleted_at", "device_id")

DDL = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE task (
  {common}, title TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done')),
  due TEXT, completed_at TEXT,
  source TEXT NOT NULL DEFAULT 'manual', source_ref TEXT, source_time TEXT);
CREATE TABLE reminder (
  {common}, text TEXT NOT NULL, due_at TEXT NOT NULL,
  repeat TEXT CHECK (repeat IN ('daily','weekdays','weekly')),
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','fired')),
  fired_at TEXT, task_id TEXT,
  source TEXT NOT NULL DEFAULT 'manual', source_ref TEXT, source_time TEXT);
CREATE TABLE conversation ({common}, title TEXT NOT NULL DEFAULT '');
CREATE TABLE message (
  {common}, conversation_id TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('user','assistant')),
  text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'typed');
CREATE TABLE memory ({common}, text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'typed');
CREATE TABLE activity (
  {common}, kind TEXT NOT NULL, summary TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'ok');
CREATE TABLE changes (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT NOT NULL, entity_id TEXT NOT NULL);
CREATE INDEX message_by_conversation ON message (conversation_id, created_at);
CREATE INDEX reminder_due ON reminder (status, due_at);
CREATE INDEX activity_recent ON activity (created_at);
CREATE VIRTUAL TABLE message_fts USING fts5(text, content='message', tokenize='porter unicode61');
CREATE TRIGGER message_ai AFTER INSERT ON message BEGIN
  INSERT INTO message_fts(rowid, text) VALUES (new.rowid, new.text); END;
CREATE TRIGGER message_au AFTER UPDATE ON message BEGIN
  INSERT INTO message_fts(message_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
  INSERT INTO message_fts(rowid, text) VALUES (new.rowid, new.text); END;
""".replace("{common}", "id TEXT PRIMARY KEY, created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, deleted_at TEXT, device_id TEXT NOT NULL")

DDL_2 = """
CREATE TABLE job (
  {common}, request TEXT NOT NULL, conversation_id TEXT NOT NULL, message_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'waiting'
    CHECK (status IN ('waiting','running','done','failed','cancelled')),
  claimed_by TEXT, claimed_at TEXT, finished_at TEXT, result TEXT NOT NULL DEFAULT '');
CREATE TABLE conflict (
  {common}, record_entity TEXT NOT NULL, record_id TEXT NOT NULL, label TEXT NOT NULL, fields TEXT NOT NULL,
  kept_device TEXT NOT NULL, other_device TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved')));
CREATE TABLE peer (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL,
  paired_at TEXT NOT NULL, last_seen TEXT);
CREATE TABLE received (record_id TEXT PRIMARY KEY, updated_at TEXT NOT NULL, device_id TEXT NOT NULL);

CREATE TABLE wa_chat (id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE wa_import (
  id TEXT PRIMARY KEY, chat_id TEXT, source TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
  status TEXT NOT NULL, messages INTEGER NOT NULL DEFAULT 0, added INTEGER NOT NULL DEFAULT 0,
  duplicates INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
CREATE TABLE wa_message (
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, import_id TEXT NOT NULL, position INTEGER NOT NULL,
  sent_at TEXT NOT NULL, sender TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
  match_key TEXT NOT NULL);
CREATE INDEX wa_message_key ON wa_message (chat_id, match_key);
CREATE INDEX wa_message_any_key ON wa_message (match_key);
CREATE INDEX wa_message_time ON wa_message (chat_id, sent_at, position);
CREATE TABLE wa_media (
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, message_id TEXT, kind TEXT NOT NULL,
  filename TEXT NOT NULL DEFAULT '', path TEXT NOT NULL DEFAULT '', sha256 TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, link TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  seconds REAL, transcript TEXT NOT NULL DEFAULT '', transcript_status TEXT NOT NULL DEFAULT 'none');
CREATE INDEX wa_media_message ON wa_media (message_id);
CREATE INDEX wa_media_chat ON wa_media (chat_id, state);
CREATE TABLE wa_suggestion (
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, message_id TEXT NOT NULL, media_id TEXT, kind TEXT NOT NULL,
  title TEXT NOT NULL, due TEXT, status TEXT NOT NULL DEFAULT 'new', task_id TEXT,
  UNIQUE (message_id, title));
CREATE VIRTUAL TABLE wa_fts USING fts5(
  text, message_id UNINDEXED, media_id UNINDEXED, chat_id UNINDEXED, tokenize='porter unicode61');
""".replace("{common}", "id TEXT PRIMARY KEY, created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, deleted_at TEXT, device_id TEXT NOT NULL")

# Kept on this computer only: conversation state, and Claude Code sessions.
DDL_3 = """
CREATE TABLE conversation_state (conversation_id TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE turn (
  message_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, created_at TEXT NOT NULL,
  kind TEXT NOT NULL, resolved TEXT NOT NULL, topic TEXT, action TEXT, ok INTEGER,
  calls TEXT NOT NULL DEFAULT '[]');  -- each tool run: name, arguments, ok, result
CREATE INDEX turn_by_conversation ON turn (conversation_id, created_at);
CREATE TABLE claude_session (
  id TEXT PRIMARY KEY, path TEXT NOT NULL, read_to INTEGER NOT NULL DEFAULT 0, project TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '', first_text TEXT NOT NULL DEFAULT '', last_text TEXT NOT NULL DEFAULT '',
  started_at TEXT NOT NULL DEFAULT '', last_at TEXT NOT NULL DEFAULT '', messages INTEGER NOT NULL DEFAULT 0,
  results TEXT NOT NULL DEFAULT '[]');
CREATE VIRTUAL TABLE claude_fts USING fts5(
  text, session_id UNINDEXED, role UNINDEXED, at UNINDEXED, tokenize='porter unicode61');
CREATE TABLE claude_run (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL DEFAULT '', parent_id TEXT, conversation_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('work','review','follow_up')), objective TEXT NOT NULL,
  folder TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('queued','running','done','failed','stopped','limited')),
  review INTEGER NOT NULL DEFAULT 0, round INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
  progress TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '');
"""

# Kept on this computer only: who is who in imported chats, and the writing style learned from them.
DDL_4 = """
ALTER TABLE wa_chat ADD COLUMN source TEXT NOT NULL DEFAULT 'whatsapp';
ALTER TABLE wa_chat ADD COLUMN thread TEXT NOT NULL DEFAULT '';
ALTER TABLE wa_chat ADD COLUMN molly TEXT NOT NULL DEFAULT '';  -- the participant Molly is named after
ALTER TABLE wa_media ADD COLUMN import_id TEXT NOT NULL DEFAULT '';  -- the import its file came from
ALTER TABLE wa_media ADD COLUMN speaker TEXT NOT NULL DEFAULT '';  -- molly or other, once the user has said
ALTER TABLE wa_media ADD COLUMN clip TEXT NOT NULL DEFAULT '';  -- how well it would do as a voice reference
UPDATE wa_media SET import_id=COALESCE(
  (SELECT import_id FROM wa_message WHERE id=wa_media.message_id),
  (SELECT id FROM wa_import WHERE chat_id=wa_media.chat_id ORDER BY started_at DESC LIMIT 1), '');
CREATE TABLE persona (
  id INTEGER PRIMARY KEY CHECK (id = 1), built_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  basis TEXT NOT NULL, styles TEXT NOT NULL);
"""

# Also local only: what outside sources last said, what the user was told, and actions waiting for approval.
DDL_CHECKS = """
CREATE TABLE source_item (
  source TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
  due TEXT, starts TEXT, ends TEXT, link TEXT NOT NULL DEFAULT '', sender TEXT NOT NULL DEFAULT '', grp TEXT NOT NULL DEFAULT '',
  at TEXT, first_seen TEXT NOT NULL, changed_at TEXT, changes TEXT NOT NULL DEFAULT '[]', gone_at TEXT,
  status TEXT NOT NULL DEFAULT 'new', task_id TEXT, PRIMARY KEY (source, id));
CREATE INDEX source_item_due ON source_item (due);
CREATE TABLE check_state (
  id TEXT PRIMARY KEY, last_try TEXT, last_success TEXT, problem TEXT NOT NULL DEFAULT '', failures INTEGER NOT NULL DEFAULT 0);
CREATE TABLE notice (
  id TEXT PRIMARY KEY, created_at TEXT NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
  link TEXT NOT NULL DEFAULT '', shown_at TEXT);
CREATE TABLE approval (
  id TEXT PRIMARY KEY, tool TEXT NOT NULL, arguments TEXT NOT NULL, summary TEXT NOT NULL, created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL, decided_at TEXT, result TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','declined','expired','running','done','failed')));
ALTER TABLE claude_run ADD COLUMN resume_at TEXT;  -- when work stopped by the plan's limit carries on
"""

# Entry n takes a database from version n to n+1. Only ever add to the end: people have databases at every version.
MIGRATIONS = [DDL, DDL_2, DDL_3, DDL_4, DDL_CHECKS]
SCHEMA_VERSION = len(MIGRATIONS)


def iso(dt: datetime) -> str:
    """UTC with fixed-width milliseconds, so string order equals time order."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def now_iso() -> str:
    return iso(datetime.now(timezone.utc))


class Store:
    def __init__(self, path: Path | str):
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.changed = threading.Condition()  # notified after each committed change, for waiting devices
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"This database was written by a newer Molly (schema {version}). Update the app.")
        if version < SCHEMA_VERSION:
            if version:
                self._copy_before_upgrade()
            self.db.executescript(f"BEGIN;{''.join(MIGRATIONS[version:])}PRAGMA user_version={SCHEMA_VERSION};COMMIT;")
        self.device_id = self.get_meta("device_id") or ""
        if not self.device_id:
            self.device_id = f"windows-{uuid.uuid4().hex[:8]}"
            self.set_meta("device_id", self.device_id)

    def _copy_before_upgrade(self) -> None:
        folder = Path(self.path).parent / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        copy = sqlite3.connect(folder / f"before-schema-{SCHEMA_VERSION}.db")
        try:
            self.db.backup(copy)
        finally:
            copy.close()

    def close(self) -> None:
        with self.lock:
            self.db.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self.lock:
            if self.db.in_transaction:  # nested: the outer block commits
                yield
                return
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")
        with self.changed:
            self.changed.notify_all()

    def query(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, params)]

    # Local-only settings (never synced)
    def get_meta(self, key: str) -> str | None:
        rows = self.query("SELECT value FROM meta WHERE key=?", (key,))
        return rows[0]["value"] if rows else None

    def set_meta(self, key: str, value: str) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    # Generic record access
    def create(self, entity: str, **values: Any) -> dict[str, Any]:
        self._check(entity, values)
        now = now_iso()
        row = {"id": str(uuid.uuid4()), "created_at": now, "updated_at": now,
               "device_id": self.device_id, **values}
        with self.transaction():
            self.db.execute(
                f"INSERT INTO {entity} ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                list(row.values()))
            self._changed(entity, row["id"])
        return self.get(entity, row["id"])

    def update(self, entity: str, id: str, **values: Any) -> dict[str, Any]:
        self._check(entity, values)
        return self._write(entity, id, values)

    def delete(self, entity: str, id: str) -> dict[str, Any]:
        return self._write(entity, id, {"deleted_at": now_iso()})

    def restore(self, entity: str, id: str) -> dict[str, Any]:
        return self._write(entity, id, {"deleted_at": None})

    def get(self, entity: str, id: str) -> dict[str, Any] | None:
        self._check(entity, {})
        rows = self.query(f"SELECT * FROM {entity} WHERE id=?", (id,))
        return rows[0] if rows else None

    def _write(self, entity: str, id: str, values: dict[str, Any]) -> dict[str, Any]:
        with self.transaction():
            old = self.get(entity, id)
            if old is None:
                raise KeyError(f"No {entity} with id {id}")
            # Always move forward, even if this device's clock runs behind.
            stamp = max(now_iso(), iso(parse_iso(old["updated_at"]) + timedelta(milliseconds=1)))
            values = {**values, "updated_at": stamp, "device_id": self.device_id}
            self.db.execute(
                f"UPDATE {entity} SET {','.join(f'{k}=?' for k in values)} WHERE id=?",
                [*values.values(), id])
            self._changed(entity, id)
            return self.get(entity, id)

    def _changed(self, entity: str, id: str) -> None:
        self.db.execute("INSERT INTO changes (entity, entity_id) VALUES (?,?)", (entity, id))

    @staticmethod
    def _check(entity: str, values: dict[str, Any]) -> None:
        unknown = set(values) - set(ENTITIES[entity])
        if unknown:
            raise ValueError(f"Unknown {entity} fields: {sorted(unknown)}")

    # Tasks
    def tasks(self, status: str = "open") -> list[dict[str, Any]]:
        order = "completed_at DESC" if status == "done" else "due IS NULL, due, created_at"
        return self.query(
            f"SELECT * FROM task WHERE deleted_at IS NULL AND status=? ORDER BY {order}", (status,))

    def set_task_done(self, id: str, done: bool) -> dict[str, Any]:
        return self.update("task", id, status="done" if done else "open",
                           completed_at=now_iso() if done else None)

    # Reminders
    def reminders(self) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM reminder WHERE deleted_at IS NULL "
                          "AND status='pending' ORDER BY due_at")

    # Conversations
    def messages(self, conversation_id: str, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.query("SELECT * FROM message WHERE conversation_id=? AND deleted_at IS NULL "
                          "ORDER BY created_at DESC, rowid DESC LIMIT ?", (conversation_id, limit))
        return rows[::-1]

    def latest_conversation(self) -> str | None:
        rows = self.query("SELECT conversation_id FROM message WHERE deleted_at IS NULL "
                          "ORDER BY created_at DESC, rowid DESC LIMIT 1")
        return rows[0]["conversation_id"] if rows else None

    def search_messages(self, text: str, limit: int = 50) -> list[dict[str, Any]]:
        words = re.findall(r"\w+", text)
        if not words:
            return []
        match = " ".join(f'"{w}"*' for w in words)
        return self.query(
            "SELECT m.* FROM message_fts f JOIN message m ON m.rowid=f.rowid "
            "WHERE message_fts MATCH ? AND m.deleted_at IS NULL "
            "ORDER BY m.created_at DESC LIMIT ?", (match, limit))

    def conversation_state(self, conversation_id: str) -> dict[str, Any]:
        rows = self.query("SELECT state FROM conversation_state WHERE conversation_id=?", (conversation_id,))
        return json.loads(rows[0]["state"]) if rows else {}

    def save_turn(self, conversation_id: str, state: dict[str, Any], message_id: str, **turn: Any) -> None:
        """What a message was understood to mean and what really happened, with the state that leaves."""
        row = {"message_id": message_id, "conversation_id": conversation_id, "created_at": now_iso(), **turn}
        with self.transaction():
            self.db.execute(f"INSERT OR REPLACE INTO turn ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
            self.save_state(conversation_id, state)

    def save_state(self, conversation_id: str, state: dict[str, Any]) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO conversation_state VALUES (?,?,?)",
                            (conversation_id, json.dumps(state, ensure_ascii=False), now_iso()))

    # Work sent from another device
    def waiting_jobs(self) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM job WHERE deleted_at IS NULL AND status='waiting' ORDER BY created_at")

    def claim_job(self, id: str) -> bool:
        """True for exactly one caller. A claimed job is never started again."""
        with self.transaction():
            job = self.get("job", id)
            if not job or job["deleted_at"] or job["status"] != "waiting":
                return False
            self.update("job", id, status="running", claimed_by=self.device_id, claimed_at=now_iso())
            return True

    def finish_job(self, id: str, status: str, result: str) -> None:
        with self.transaction():
            if self.get("job", id)["status"] == "running":
                self.update("job", id, status=status, result=result, finished_at=now_iso())

    def fail_interrupted_jobs(self) -> int:
        """Jobs this device was running when it closed. They may have half finished, so never rerun them."""
        rows = self.query("SELECT id FROM job WHERE status='running' AND claimed_by=?", (self.device_id,))
        for row in rows:
            self.finish_job(row["id"], "failed", "Molly closed on Windows while working on this. It was not run "
                            "again, in case part of it was already done. Check Activity, then send it again if needed.")
        return len(rows)

    def conflicts(self) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM conflict WHERE deleted_at IS NULL AND status='open' ORDER BY created_at DESC")

    def last_seq(self) -> int:
        return self.query("SELECT COALESCE(MAX(seq),0) n FROM changes")[0]["n"]

    # Memory and activity
    def memories(self) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM memory WHERE deleted_at IS NULL ORDER BY created_at")

    def log(self, kind: str, summary: str, detail: Any = "", status: str = "ok") -> dict[str, Any]:
        if not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False, default=str)
        return self.create("activity", kind=kind, summary=summary, detail=detail, status=status)

    def activities(self, limit: int = 300) -> list[dict[str, Any]]:
        return self.query("SELECT * FROM activity WHERE deleted_at IS NULL "
                          "ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))

    def backup(self, folder: Path, keep: int = 7) -> Path | None:
        """One snapshot per day; the oldest beyond `keep` are removed."""
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"molly-{datetime.now():%Y-%m-%d}.db"
        if target.exists():
            return None
        tmp = target.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        copy = sqlite3.connect(tmp)
        try:
            with self.lock:
                self.db.backup(copy)
        finally:
            copy.close()
        tmp.replace(target)
        for old in sorted(folder.glob("molly-*.db"))[:-keep]:
            old.unlink()
        return target
