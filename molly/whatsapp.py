"""Imports official WhatsApp and Instagram chat exports, and searches them.

A WhatsApp export is a ZIP or folder holding one text file and, optionally, its media. An Instagram
export (see instagram.py) holds every conversation, so the user picks which to keep. Nothing here is
synced or sent anywhere: chats, media copies and transcripts stay in the local database and data
folder. Chat names and text are never logged.
"""
from __future__ import annotations

import hashlib
import logging
import re
import shutil
import threading
import traceback
import uuid
from bisect import bisect
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from . import instagram
from .control import Stopped, StopControl, Token
from .exports import (
    DAMAGED, MARKS, MAX_FILE, PICTURES, Entry, Export, ImportProblem, Message, media_kind, open_export, read_all)
from .store import Store, iso, now_iso
from .when import parse_when

log = logging.getLogger(__name__)
MAX_TEXT = 200_000_000
NOTE_LIMIT_S = 60 * 60
SOURCES = {"whatsapp": "WhatsApp", "instagram": "Instagram"}

_WHEN = (r"(\d{1,4})[/.\-](\d{1,2})[/.\-](\d{1,4}),?\s+(\d{1,2})[:.](\d{2})(?:[:.](\d{2}))?"
         r"(?:\s*([ap])\.?\s?m\b\.?)?")
HEADER = re.compile(rf"^(?:\[{_WHEN}\]\s*|{_WHEN}\s+-\s+)(.*)$", re.I | re.S)
SENDER = re.compile(r"^([^:\n]{1,80}?):(?: (.*)|)$", re.S)
ATTACHED = re.compile(r"^<[^:<>\n]{2,30}: ([^<>\n]+\.\w{1,5})>|^([^\n]+?\.\w{1,5}) \(([^()\n]+)\)(?=\n|$)")
OMITTED = re.compile(r"^(?:<media omitted>|(?:.{0,200} )?(image|video|audio|sticker|document|gif|contact card)"
                     r" omitted)(?=\n|$)", re.I)
SYSTEM = re.compile(r"messages and calls are end-to-end encrypted|you deleted this message|this message was deleted"
                    r"|missed (?:voice|video) call|created (?:this )?group|security code (?:with .+ )?changed", re.I)
EDITED = re.compile(r"\s*<this message was edited>\s*$", re.I)
SPOKEN = ("voice", "audio")
NAMED = [re.compile(p, re.I) for p in (r"^WhatsApp Chat with (.+)$", r"^WhatsApp Chat - (.+)$")]
MEDIA_DATE = re.compile(r"(?<!\d)(20\d\d)-?(\d\d)-?(\d\d)(?:-(\d\d)-(\d\d)-(\d\d))?(?!\d)")


# Reading a WhatsApp export
def read_exports(entries: list[Entry], path: Path) -> list[Export]:
    """Every WhatsApp chat among the files."""
    exports, files = [], {}
    for entry in entries:
        if entry.name.lower().endswith(".txt"):
            messages, notes = parse(read_all(entry, MAX_TEXT).decode("utf-8-sig", errors="replace"))
            if messages:
                name, named = _chat_name(entry.name, path)
                exports.append(Export(name, named, messages, files, notes))
                continue
        files.setdefault(entry.name, entry)
    if not exports:
        if any(name.lower().endswith(".zip") for name in files):
            raise ImportProblem("This folder holds ZIP files. Import one of them with Import ZIP.")
        raise ImportProblem("There is no WhatsApp or Instagram chat in here. In WhatsApp, open the chat and use More > "
                            "Export chat. In Instagram, export your information with Messages included. Then choose the ZIP.")
    for export in exports:
        _find_media(export)
        export.alone = len(exports) == 1
    for export in exports:  # a file another chat mentions isn't this one's
        others = {m.filename for e in exports if e is not export for m in e.messages} - {m.filename for m in export.messages}
        export.files = {n: f for n, f in files.items() if n not in others}
    return exports


def _chat_name(text_file: str, path: Path) -> tuple[str, bool]:
    for stem in (Path(text_file).stem, path.name if path.is_dir() else path.stem):
        stem = re.sub(r"\s*\(\d+\)$", "", stem.translate(MARKS))
        for pattern in NAMED:
            if m := pattern.match(stem):
                return m[1].strip(), True
    return (path.name if path.is_dir() else path.stem) or "WhatsApp chat", False


def parse(text: str) -> tuple[list[Message], list[str]]:
    """Messages from an export's text file, in either the Android or the iPhone layout."""
    messages: list[Message] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.translate(MARKS)
        m = HEADER.match(line)
        if not m:
            if messages:
                messages[-1].text += "\n" + line
            continue
        groups = m.groups()
        parts, rest = (groups[:7] if groups[0] else groups[7:14]), groups[14]
        who = SENDER.match(rest)
        messages.append(Message(sender=who[1].strip() if who else "", text=(who[2] or "") if who else rest, parts=parts))
    order, note = _date_order([m.parts for m in messages])
    kept, bad = [], 0
    for message in messages:
        try:
            message.sent_at = _moment(message.parts, order).isoformat(timespec="seconds")
        except ValueError:
            bad += 1
            continue
        message.text = EDITED.sub("", message.text).strip()
        if not message.sender or SYSTEM.search(message.text[:200]):
            message.kind = "system"
        elif m := OMITTED.match(message.text):
            kind = (m[1] or "").lower()
            message.kind = "media"
            message.media_kind = {"contact card": "contact", "gif": "video"}.get(kind, kind) or "unknown"
            message.text = message.text[m.end():].strip()
        kept.append(message)
    notes = [note] if note else []
    if bad:
        notes.append(f"{bad} message(s) had dates that could not be read and were left out.")
    return kept, notes


def _moment(parts: tuple, order: str) -> datetime:
    a, b, c, hour, minute, second = (int(p or 0) for p in parts[:6])
    year, month, day = {"ymd": (a, b, c), "dmy": (c, b, a), "mdy": (c, a, b)}[order]
    if parts[6]:
        hour = hour % 12 + (12 if parts[6].lower() == "p" else 0)
    return datetime(year + 2000 if year < 100 else year, month, day, hour, minute, second)


def _date_order(dates: list[tuple]) -> tuple[str, str]:
    """Exports use the phone's own date style and don't say which. Messages are in time order, so
    the reading that is possible and never jumps backwards is the right one."""
    if any(len(d[0]) == 4 for d in dates):
        return "ymd", ""
    scores = {}
    for order in ("dmy", "mdy"):
        bad = back = 0
        last = None
        for parts in dates:
            try:
                moment = _moment(parts, order)
            except ValueError:
                bad += 1
                continue
            back += last is not None and moment < last - timedelta(days=1)
            last = moment
        scores[order] = (bad, back)
    if scores["mdy"] < scores["dmy"]:
        return "mdy", ""
    unclear = scores["mdy"] == scores["dmy"] and any(d[0] != d[1] for d in dates)
    return "dmy", ("The dates could be day first or month first. Day first was assumed, so check one you know."
                   if unclear else "")


def _find_media(export: Export) -> None:
    for message in export.messages:
        if message.kind != "text" or not (m := ATTACHED.match(message.text)):
            continue
        name = (m[1] or m[2]).strip()
        # Other phone languages translate "file attached", so accept any wording if the file is there.
        if m[1] or m[3].lower() == "file attached" or name in export.files:
            message.kind, message.filename, message.media_kind = "media", name, media_kind(name)
            message.text = message.text[m.end():].strip()


# Finding possible tasks
_WORDS = r"(?P<do>[a-z][^.!?\n]{4,160})"
REQUESTS = [re.compile(p, re.I) for p in (
    rf"\b(?:can|could|would|will) (?:you|u)(?: please| pls)?\s+{_WORDS}",
    rf"\b(?:don'?t|do not) forget(?: to)?\s+{_WORDS}",
    rf"\b(?:remember|make sure)(?: to| you)\s+{_WORDS}",
    rf"\b(?:you|u|we) (?:need to|have to|should|must|gotta)\s+{_WORDS}",
    rf"\b(?:please|pls)\s+{_WORDS}")]
PROMISES = [re.compile(p, re.I) for p in (
    rf"\bi(?:'ll| will|'m going to| am going to|'m gonna| need to| have to| must| promise to)\s+{_WORDS}",)]
NOT_TASKS = re.compile(r"^(?:be\b|see\b|have\b|not\b|never\b|probably\b|let you know|know\b|think\b|miss\b|love\b"
                       r"|believe\b|tell me|stop\b|wait\b|say\b|look\b)", re.I)


def find_tasks(text: str, sent_at: str) -> list[dict[str, Any]]:
    """Possible requests and promises, from wording alone. Dates are read from when it was sent."""
    found, sent = [], datetime.fromisoformat(sent_at)
    for sentence in re.split(r"(?<=[.!?])\s+|\n", text.replace("\u2019", "'")):
        for kind, patterns in (("request", REQUESTS), ("promise", PROMISES)):
            m = next((m for p in patterns if (m := p.search(sentence))), None)
            if not m or NOT_TASKS.match(m["do"]):
                continue
            when = parse_when(m["do"], sent)
            title = (when.rest if when else m["do"]).strip(" ,;:-")
            title = re.sub(r"\s+(?:please|pls|thanks|thank you|ok|okay)$", "", title, flags=re.I)
            if when is None:
                when = parse_when(sentence, sent)
            if len(title.split()) >= 2:
                found.append({"kind": kind, "title": title[:1].upper() + title[1:], "due": when.due if when else None})
            break
    return found


# Storing and transcribing
@dataclass
class Transcript:
    text: str
    unsure: bool = False


@dataclass
class Found:
    """A conversation in an Instagram export, listed so the user can choose. Kept in memory only."""
    id: str
    name: str
    people: list[str]
    messages: int
    notes: int
    known: bool  # some of it is already imported


def log_failure(what: str, exc: BaseException) -> None:
    """Where something failed, without the message, which could quote a chat."""
    where = ", ".join(f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)[-4:])
    log.error("%s: %s at %s", what, type(exc).__name__, where)


@contextmanager
def erasing(store: Store) -> Iterator[None]:
    """A transaction whose deleted rows are overwritten, rather than left in the file as free space."""
    with store.lock:
        store.db.execute("PRAGMA secure_delete=ON")
        try:
            with store.transaction():
                yield
            store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        finally:
            store.db.execute("PRAGMA secure_delete=OFF")


class _Work(Token):
    """Cancelled by Molly's Stop, or by the import's own Stop button."""

    def __init__(self, control: StopControl):
        super().__init__(control, control.epoch)
        self.stopped = False

    @property
    def cancelled(self) -> bool:
        return self.stopped or self._control.stopped  # stopping one spoken reply doesn't end an import


class WhatsApp:
    """Runs one slow piece of work on the chats at a time. Emits: whatsapp {stage, text, done, total}."""

    def __init__(self, store: Store, folder: Path, control: StopControl, emit: Callable[[str, dict[str, Any]], None],
                 transcribe: Callable[[Path, Token], tuple[float, Transcript]]):
        self.store, self.folder, self.control, self.emit, self._hear = store, folder, control, emit, transcribe
        self._busy = threading.Lock()
        self._work: _Work | None = None
        self.found: list[Found] = []  # an Instagram export's conversations, waiting for the user to choose
        self.found_in: Path | None = None
        with store.transaction():
            cut = store.db.execute("UPDATE wa_import SET status='interrupted', finished_at=? WHERE status='running'", (now_iso(),))
        if cut.rowcount:
            self._sweep()

    @property
    def busy(self) -> bool:
        return self._busy.locked()

    def start_import(self, path: Path, pictures: bool = False, threads: list[str] | None = None) -> bool:
        """Import a chat. An Instagram export is only listed, in `found`, until called again with the chosen threads."""
        def work(token: Token) -> tuple[str, str] | None:
            if threads is None:
                try:
                    self.find_threads(path, token)
                except ImportProblem as exc:
                    self._finish(self._record(path), "failed", str(exc))
                    raise
                if self.found:
                    return "choose", ""
            self.import_export(path, token, pictures, threads)
            self.transcribe_pending(token)
        return self.run(work)

    def cancel(self) -> None:
        if self._work:
            self._work.stopped = True

    def start_transcribing(self, retry: bool = False, only: list[str] | None = None) -> bool:
        if retry:
            with self.store.transaction():
                self.store.db.execute("UPDATE wa_media SET transcript_status='pending' WHERE transcript_status='failed'")
        return self.run(lambda token: self.transcribe_pending(token, only))

    def run(self, work: Callable[[Token], Any]) -> bool:
        """Do slow work in the background. It may return the (stage, text) to finish with."""
        if self.control.stopped or not self._busy.acquire(blocking=False):
            return False
        token = self._work = _Work(self.control)
        self.found = []

        def run() -> None:
            end = ("done", "")
            try:
                result = work(token)
                end = result if isinstance(result, tuple) else end
            except Stopped:
                end = ("stopped", "Stopped. What was already finished is kept, and nothing half done was saved.")
            except ImportProblem as exc:
                end = ("error", str(exc))
            except Exception as exc:
                log_failure("Work on the chats failed", exc)
                end = ("error", f"Something went wrong ({type(exc).__name__}). Nothing half done was saved.")
            finally:
                self._busy.release()
                self.emit("whatsapp", {"stage": end[0], "text": end[1], "done": 0, "total": 0})
        threading.Thread(target=run, name="whatsapp", daemon=True).start()
        return True

    def progress(self, stage: str, text: str, done: int = 0, total: int = 0) -> None:
        self.emit("whatsapp", {"stage": stage, "text": text, "done": done, "total": total})

    # Importing
    def find_threads(self, path: Path, token: Token) -> list[Found]:
        """List an Instagram export's conversations. Nothing about them is saved or logged."""
        entries, close = open_export(path, token.check)
        try:
            threads, found = instagram.find(entries), []
            known = {r["thread"] for r in self.store.query("SELECT thread FROM wa_chat WHERE source='instagram'")}
            for n, thread in enumerate(threads):
                self.progress("reading", f"Listing conversations, {n + 1} of {len(threads)}", n, len(threads))
                try:
                    chat = thread.read(path.name, token.check)
                except ImportProblem as exc:
                    if len(threads) == 1:
                        raise
                    log_failure("Left a damaged conversation out of the list", exc)
                    continue
                notes = sum(m.media_kind == "voice" for m in chat.messages)
                found.append(Found(thread.id, chat.name, chat.people, len(chat.messages), notes, chat.thread in known))
        finally:
            close()
        if threads and not found:
            raise ImportProblem("Every conversation in this export is damaged or empty.")
        self.found, self.found_in = sorted(found, key=lambda f: -f.messages), path
        return self.found

    def import_export(self, path: Path, token: Token, pictures: bool = False, threads: list[str] | None = None) -> list[dict[str, Any]]:
        """Import a WhatsApp export, or the chosen threads of an Instagram one. Each chat is saved whole or not at all."""
        row, results = self._record(path), []
        self.progress("reading", f"Reading {path.name}…")
        try:
            entries, close = open_export(path, token.check)
            try:
                if threads is None:
                    chats: Any = read_exports(entries, path)
                else:  # one at a time, so only one is in memory
                    chats = (t.read(path.name, token.check) for t in instagram.find(entries) if t.id in threads)
                for export in chats:
                    row = row or self._record(path)
                    results.append(self._import_chat(row, export, token, pictures))
                    row = ""
            finally:
                close()
            if not results:
                raise ImportProblem("None of the chosen conversations are in this export any more.")
        except BaseException as exc:
            row = row or self._record(path)
            self._sweep()
            status = "stopped" if isinstance(exc, Stopped) else "failed"
            note = str(exc) if isinstance(exc, ImportProblem) else "" if status == "stopped" else "Something went wrong."
            self._finish(row, status, note)
            raise
        added = sum(r["added"] for r in results)
        # The chat's name is left out, because activity syncs to the phone and chats must not.
        what = "a WhatsApp chat" if threads is None else f"{len(results)} Instagram chat{'s' if len(results) != 1 else ''}"
        self.store.log("action", f"Imported {what}: {added} new messages")
        return results

    def _record(self, path: Path) -> str:
        id = str(uuid.uuid4())
        with self.store.transaction():
            self.store.db.execute("INSERT INTO wa_import (id, source, started_at, status) VALUES (?,?,?,'running')",
                                  (id, path.name, now_iso()))
        return id

    def _finish(self, row: str, status: str, note: str) -> None:
        with self.store.transaction():
            self.store.db.execute("UPDATE wa_import SET status=?, finished_at=?, note=? WHERE id=?", (status, now_iso(), note, row))

    def _import_chat(self, id: str, export: Export, token: Token, pictures: bool) -> dict[str, Any]:
        saved: dict[str, dict[str, Any]] = {}
        wanted = {n: e for n, e in export.files.items() if pictures or media_kind(n) not in PICTURES}
        for name, entry in export.files.items():
            if name not in wanted:
                saved[name] = {"state": "skipped", "size": entry.size, "note": "You chose not to copy photos, videos and stickers."}
        self.folder.mkdir(parents=True, exist_ok=True)
        if sum(e.size for e in wanted.values()) > shutil.disk_usage(self.folder).free - 200_000_000:
            raise ImportProblem("There isn't enough free disk space to copy these files. Free some up, or leave out photos and videos.")
        for n, (name, entry) in enumerate(wanted.items()):
            token.check()
            self.progress("copying", f"Copying files, {n + 1} of {len(wanted)}", n, len(wanted))
            saved[name] = self._keep(entry, token)
        self.progress("saving", "Saving messages and checking for duplicates…")
        token.check()
        with self.store.transaction():  # stopping part way undoes all of it
            return self._save(id, export, saved, token)

    def _keep(self, entry: Entry, token: Token) -> dict[str, Any]:
        """Copy one file under a name made from its contents, so the same file is stored once."""
        suffix = re.sub(r"[^a-z0-9.]", "", Path(entry.name).suffix.lower())[:10]
        partial = self.folder / f"{uuid.uuid4().hex}.part"
        digest, size = hashlib.sha256(), 0
        try:
            with entry.open() as source, open(partial, "wb") as out:
                while chunk := source.read(1 << 20):
                    token.check()
                    size += len(chunk)
                    if size > MAX_FILE:
                        return {"state": "failed", "note": "This file is larger than 2 GB, so it was not copied."}
                    digest.update(chunk)
                    out.write(chunk)
            name = digest.hexdigest()
            target = self.folder / name[:2] / (name + suffix)
            target.parent.mkdir(exist_ok=True)
            if target.exists():
                partial.unlink()
            else:
                partial.replace(target)
            return {"state": "present", "path": target.relative_to(self.folder).as_posix(), "sha256": name, "size": size}
        except DAMAGED as exc:
            log_failure("Could not copy an attachment", exc)
            return {"state": "failed", "note": "This file is damaged in the export, so it could not be copied."}
        finally:
            partial.unlink(missing_ok=True)

    def _sweep(self) -> int:
        """Delete copies no chat uses. Returns how many could not be deleted, usually because another app has them open."""
        used, stuck = {r["path"] for r in self.store.query("SELECT DISTINCT path FROM wa_media")}, 0
        for file in list(self.folder.rglob("*")):
            if file.is_file() and file.relative_to(self.folder).as_posix() not in used:
                try:
                    file.unlink()
                except OSError:
                    stuck += 1
        return stuck

    def _find_chat(self, export: Export) -> tuple[str, str]:
        by = ("thread=?", export.thread) if export.source == "instagram" else ("name=? COLLATE NOCASE", export.name)
        rows = self.store.query(f"SELECT id FROM wa_chat WHERE source=? AND {by[0]}", (export.source, by[1]))
        if rows and export.source == "instagram":
            return rows[0]["id"], ""
        keys = list(dict.fromkeys(m.key for m in export.messages if m.kind == "text" and len(m.text) > 3))[:3000]
        shared: dict[str, int] = {}
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            for row in self.store.query(f"SELECT chat_id, COUNT(DISTINCT match_key) n FROM wa_message m JOIN wa_chat c ON c.id=m.chat_id "
                                        f"WHERE c.source=? AND match_key IN ({','.join('?' * len(part))}) GROUP BY chat_id",
                                        [export.source, *part]):
                shared[row["chat_id"]] = shared.get(row["chat_id"], 0) + row["n"]
        best = max(shared, key=shared.get, default=None)
        sure = best is not None and (shared[best] >= 3 or shared[best] == len(keys) >= 2)
        if rows and (rows[0]["id"] in shared or not sure):
            note = "" if rows[0]["id"] in shared else ("Added to an existing chat with the same name, but no messages "
                                                       "overlap. Check they are the same chat.")
            return rows[0]["id"], note
        if sure:
            name = self.store.query("SELECT name FROM wa_chat WHERE id=?", (best,))[0]["name"]
            return best, f"Recognised as “{name}”, because {shared[best]} messages match."
        id = str(uuid.uuid4())
        self.store.db.execute("INSERT INTO wa_chat (id, name, created_at, source, thread) VALUES (?,?,?,?,?)",
                              (id, export.name, now_iso(), export.source, export.thread))
        return id, "" if export.named else "The export doesn't name the chat, so its file name was used."

    def _line_up(self, chat_id: str, messages: list[Message]) -> bool:
        """Instagram's HTML gives times in a zone it doesn't name, so one message can be hours apart in two exports.
        Longer messages found once in both show by how much, and those near them in time are moved the same way."""
        def once(rows: Iterator[tuple[str, str, str]]) -> dict[tuple, datetime]:
            seen: dict[tuple, datetime | None] = {}
            for sent_at, sender, text in rows:
                if len(text) > 15:
                    key = (sender, " ".join(text.split()))
                    seen[key] = None if key in seen else datetime.fromisoformat(sent_at[:16])
            return {k: t for k, t in seen.items() if t}
        old = once((r["sent_at"], r["sender"], r["text"]) for r in self.store.query(
            "SELECT sent_at, sender, text FROM wa_message WHERE chat_id=? AND kind='text'", (chat_id,)))
        new = once((m.sent_at, m.sender, m.text) for m in messages if m.kind == "text")
        gaps = {new[k]: old[k] - new[k] for k in new.keys() & old.keys()}
        usual = {gap for gap, n in Counter(gaps.values()).items() if n >= 3 and abs(gap) <= timedelta(hours=26) and gap.seconds % 900 == 0}
        marks = sorted((at, gap) for at, gap in gaps.items() if gap in usual)
        if not any(gap for _, gap in marks):
            return False
        for m in messages:
            at = datetime.fromisoformat(m.sent_at)
            i = bisect(marks, (at,))
            gap = min(marks[max(0, i - 1):i + 1], key=lambda mark: abs(mark[0] - at))[1]
            m.sent_at = (at + gap).isoformat(timespec="seconds")
        return True

    def _save(self, import_id: str, export: Export, saved: dict[str, dict], token: Token) -> dict[str, Any]:
        db, notes = self.store.db, list(export.notes)
        chat_id, note = self._find_chat(export)
        if export.source == "instagram" and self._line_up(chat_id, export.messages):
            notes.append("Times in this export are in another time zone, so they were moved to match the earlier import.")
        notes += [note] if note else []
        known: dict[str, list[dict]] = {}
        for row in self.store.query(
                "SELECT m.id, m.match_key, d.id media_id, d.filename, d.state FROM wa_message m "
                "LEFT JOIN wa_media d ON d.message_id=m.id WHERE m.chat_id=? ORDER BY m.position", (chat_id,)):
            known.setdefault(row["match_key"], []).append(row)
        position = self.store.query("SELECT COALESCE(MAX(position),0) n FROM wa_message WHERE chat_id=?", (chat_id,))[0]["n"]
        added = duplicates = recovered = 0
        used: set[str] = set()
        for n, message in enumerate(export.messages):
            if n % 200 == 0:
                token.check()
            file, filename = saved.get(message.filename), message.filename.rpartition("/")[2]
            old = _take(known.get(message.key, []), message.kind, filename)
            if message.filename:
                used.add(message.filename)
            if old:
                duplicates += 1
                if message.kind == "media" and file and BETTER[file["state"]] > BETTER[old["state"]]:
                    self._set_file(old["media_id"], filename, message.media_kind, file, "named", "", import_id)
                    recovered += file["state"] == "present"
                continue
            position += 1
            added += 1
            id = str(uuid.uuid4())
            db.execute("INSERT INTO wa_message (id, chat_id, import_id, position, sent_at, sender, kind, text, match_key) "
                       "VALUES (?,?,?,?,?,?,?,?,?)",
                       (id, chat_id, import_id, position, message.sent_at, message.sender, message.kind,
                        message.text, message.key))
            if message.text and message.kind != "system":
                db.execute("INSERT INTO wa_fts VALUES (?,?,NULL,?)", (message.text, id, chat_id))
                if message.kind != "share":
                    self._suggest(chat_id, id, None, message.text, message.sent_at)
            if message.kind == "media":
                media_id = str(uuid.uuid4())
                state = "missing" if filename else "omitted"
                db.execute("INSERT INTO wa_media (id, chat_id, message_id, kind, filename, state, link, import_id, note) "
                           "VALUES (?,?,?,?,?,?,?,?,?)",
                           (media_id, chat_id, id, message.media_kind, filename, state, "none", import_id,
                            "The export mentions this file but doesn't contain it." if filename
                            else f"{SOURCES[export.source]} left this out of the export."))
                if file:
                    self._set_file(media_id, filename, message.media_kind, file, "named", "", import_id)
        loose = {n: f for n, f in saved.items() if n not in used and f["state"] == "present"}
        guessed = self._link_loose(chat_id, loose, export.alone, import_id)
        unnamed = sum(f["state"] == "skipped" for n, f in saved.items() if n not in used)
        if unnamed:
            notes.append(f"{unnamed} photo(s), video(s) or sticker(s) that no message mentions were skipped.")
        if recovered:
            notes.append(f"{recovered} attachment(s) missing from an earlier import were filled in.")
        if guessed:
            notes.append(f"{guessed} attachment(s) were matched by date only. Check them under Attachments.")
        result = {"id": import_id, "chat_id": chat_id, "messages": len(export.messages), "added": added,
                  "duplicates": duplicates, "note": " ".join(notes)}
        db.execute("UPDATE wa_import SET chat_id=?, messages=?, added=?, duplicates=?, note=?, status='done', "
                   "finished_at=? WHERE id=?",
                   (chat_id, len(export.messages), added, duplicates, result["note"], now_iso(), import_id))
        return result

    def _set_file(self, media_id: str, filename: str, kind: str, file: dict[str, Any], link: str, note: str, import_id: str) -> None:
        present = file["state"] == "present"
        self.store.db.execute(
            "UPDATE wa_media SET filename=?, kind=?, path=?, sha256=?, size=?, state=?, link=?, note=?, "
            "import_id=?, transcript_status=? WHERE id=?",
            (filename, kind, file.get("path", ""), file.get("sha256", ""), file.get("size", 0), file["state"], link,
             note or file.get("note", ""), import_id, "pending" if present and kind in SPOKEN else "none", media_id))

    def _link_loose(self, chat_id: str, loose: dict[str, dict], allowed: bool, import_id: str) -> int:
        """Files the chat text never mentions. One is tied to a message only when a single gap fits it."""
        gaps = self.store.query("SELECT d.id, d.kind, m.sent_at FROM wa_media d JOIN wa_message m ON m.id=d.message_id "
                                "WHERE d.chat_id=? AND d.state IN ('missing','omitted')", (chat_id,))
        have = {r["sha256"] for r in self.store.query("SELECT sha256 FROM wa_media WHERE chat_id=?", (chat_id,))}
        fits: dict[str, list[dict]] = {}
        for name in loose:
            m = MEDIA_DATE.search(name)
            day = f"{m[1]}-{m[2]}-{m[3]}" if m else None
            fits[name] = [g for g in gaps if day and g["sent_at"][:10] == day
                          and g["kind"] in ("unknown", media_kind(name), {"voice": "audio"}.get(media_kind(name)))]
        guessed = 0
        for name, file in loose.items():
            if file["sha256"] in have:
                continue
            have.add(file["sha256"])
            choice = fits[name]
            rivals = sum(choice[0] in other for other in fits.values()) if len(choice) == 1 else 0
            if allowed and rivals == 1:
                self._set_file(choice[0]["id"], name, media_kind(name), file, "guessed",
                               "Matched by date only, so it may belong to a different message.", import_id)
                guessed += 1
                continue
            media_id = str(uuid.uuid4())
            self.store.db.execute("INSERT INTO wa_media (id, chat_id, kind, state, link) VALUES (?,?,?,'present','none')",
                                  (media_id, chat_id, media_kind(name)))
            self._set_file(media_id, name.rpartition("/")[2], media_kind(name), file, "none",
                           "In the export, but no message mentions it, so its sender and time are unknown.", import_id)
        return guessed

    def _suggest(self, chat_id: str, message_id: str, media_id: str | None, text: str, sent_at: str) -> None:
        for task in find_tasks(text, sent_at):
            self.store.db.execute(
                "INSERT OR IGNORE INTO wa_suggestion (id, chat_id, message_id, media_id, kind, title, due) "
                "VALUES (?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), chat_id, message_id, media_id, task["kind"], task["title"], task["due"]))

    def transcribe_pending(self, token: Token, only: list[str] | None = None) -> int:
        """Write down the voice notes that are waiting, or just the ones with the ids in `only`."""
        rows = self.store.query("SELECT d.*, m.sent_at FROM wa_media d LEFT JOIN wa_message m ON m.id=d.message_id "
                                "WHERE d.transcript_status='pending' OR (? AND d.transcript_status='failed') ORDER BY m.sent_at",
                                (only is not None,))
        if only is not None:
            rows = [r for r in rows if r["id"] in set(only)]
        for n, row in enumerate(rows):
            token.check()
            self.progress("transcribing", f"Transcribing voice notes, {n + 1} of {len(rows)}", n, len(rows))
            try:
                seconds, heard = self._hear(self.folder / row["path"], token)
                status = "empty" if not heard.text else "unsure" if heard.unsure else "done"
            except Stopped:
                raise
            except Exception as exc:
                log_failure("Could not transcribe a voice note", exc)
                seconds, heard, status = None, Transcript(""), "failed"
            with self.store.transaction():
                self.store.db.execute("UPDATE wa_media SET seconds=?, transcript=?, transcript_status=? WHERE id=?",
                                      (seconds, heard.text, status, row["id"]))
                self.store.db.execute("DELETE FROM wa_fts WHERE media_id=?", (row["id"],))
                if heard.text:
                    self.store.db.execute("INSERT INTO wa_fts VALUES (?,?,?,?)",
                                          (heard.text, row["message_id"], row["id"], row["chat_id"]))
                    if row["message_id"]:
                        self._suggest(row["chat_id"], row["message_id"], row["id"], heard.text, row["sent_at"])
        return len(rows)

    # Deleting
    def start_removing(self, import_id: str | None) -> bool:
        def work(token: Token) -> tuple[str, str]:
            stuck = self.remove(import_id)
            return "deleted", ("Deleted." if not stuck else f"Deleted, except {stuck} file(s) another app has open. Close it and "
                               "delete any import again to remove them.")
        return self.run(work)

    def remove(self, import_id: str | None) -> int:
        """Delete one import, or all of them, with files, transcripts and suggestions. Returns how many files are stuck."""
        db = self.store.db
        with erasing(self.store):
            if import_id is None:
                for table in ("wa_fts", "wa_suggestion", "wa_media", "wa_message", "wa_import", "wa_chat"):
                    db.execute(f"DELETE FROM {table}")
            else:
                one = (import_id,)
                messages = "(SELECT id FROM wa_message WHERE import_id=?)"
                media = f"(SELECT id FROM wa_media WHERE import_id=? OR message_id IN {messages})"
                for table, column in (("wa_fts", "media_id"), ("wa_suggestion", "media_id")):
                    db.execute(f"DELETE FROM {table} WHERE {column} IN {media} OR message_id IN {messages}", one * 3)
                db.execute(f"DELETE FROM wa_media WHERE message_id IN {messages} OR (import_id=? AND message_id IS NULL)", one * 2)
                # This import only filled in a file for a message that stays.
                db.execute("UPDATE wa_media SET path='', sha256='', size=0, state='missing', link='none', seconds=NULL, transcript='', "
                           "transcript_status='none', speaker='', clip='', note='Its file was deleted with an import.', "
                           "import_id=(SELECT import_id FROM wa_message WHERE id=message_id) WHERE import_id=?", one)
                db.execute("DELETE FROM wa_message WHERE import_id=?", one)
                db.execute("DELETE FROM wa_import WHERE id=?", one)
                db.execute("DELETE FROM wa_chat WHERE id NOT IN (SELECT chat_id FROM wa_message UNION SELECT chat_id FROM wa_media)")
            db.execute("INSERT INTO wa_fts(wa_fts) VALUES ('optimize')")  # the search index otherwise keeps deleted words
        self.store.log("action", "Deleted imported chats")
        return self._sweep()

    # Reading back
    def search(self, text: str, limit: int = 100) -> list[dict[str, Any]]:
        words = re.findall(r"\w+", text)
        if not words:
            return []
        return self.store.query(
            "SELECT f.text, f.media_id, f.message_id, c.name chat, m.sent_at, m.sender, d.filename, d.link, "
            "d.transcript_status FROM wa_fts f JOIN wa_chat c ON c.id=f.chat_id LEFT JOIN wa_message m ON m.id=f.message_id "
            "LEFT JOIN wa_media d ON d.id=f.media_id WHERE wa_fts MATCH ? ORDER BY m.sent_at DESC LIMIT ?",
            (" ".join(f'"{w}"*' for w in words), limit))

    def imports(self) -> list[dict[str, Any]]:
        return self.store.query("SELECT i.*, c.name chat, c.source app FROM wa_import i LEFT JOIN wa_chat c ON c.id=i.chat_id "
                                "ORDER BY i.started_at DESC LIMIT 50")

    def media(self, spoken: bool) -> list[dict[str, Any]]:
        where = ("d.kind IN ('voice','audio') AND d.state='present'" if spoken
                 else "d.state<>'skipped' AND (d.state<>'present' OR d.link<>'named')")
        return self.store.query(
            "SELECT d.*, c.name chat, m.sender, m.sent_at FROM wa_media d JOIN wa_chat c ON c.id=d.chat_id "
            f"LEFT JOIN wa_message m ON m.id=d.message_id WHERE {where} ORDER BY m.sent_at DESC LIMIT 500")

    def skipped(self) -> list[dict[str, Any]]:
        """How many photos, videos and stickers were left out, by chat."""
        return self.store.query("SELECT c.name chat, d.kind, COUNT(*) n, SUM(d.size) size FROM wa_media d JOIN wa_chat c ON c.id=d.chat_id "
                                "WHERE d.state='skipped' GROUP BY c.id, d.kind ORDER BY c.name, n DESC")

    def suggestions(self) -> list[dict[str, Any]]:
        return self.store.query(
            "SELECT s.*, c.name chat, m.sender, m.sent_at, COALESCE(d.transcript, m.text) quote FROM wa_suggestion s "
            "JOIN wa_chat c ON c.id=s.chat_id JOIN wa_message m ON m.id=s.message_id "
            "LEFT JOIN wa_media d ON d.id=s.media_id WHERE s.status='new' ORDER BY m.sent_at DESC LIMIT 300")

    def message(self, id: str, around: int = 3) -> list[dict[str, Any]]:
        """A message with its neighbours, to show where a task or search result came from."""
        rows = self.store.query("SELECT chat_id, sent_at, position FROM wa_message WHERE id=?", (id,))
        if not rows:
            return []
        at = (rows[0]["chat_id"], rows[0]["sent_at"], rows[0]["position"])
        columns = ("SELECT m.*, d.filename, d.state, d.transcript, d.kind media_kind FROM wa_message m "
                   "LEFT JOIN wa_media d ON d.message_id=m.id WHERE m.chat_id=? AND (m.sent_at, m.position) ")
        before = self.store.query(columns + "<= (?,?) ORDER BY m.sent_at DESC, m.position DESC LIMIT ?", (*at, around + 1))
        return before[::-1] + self.store.query(columns + "> (?,?) ORDER BY m.sent_at, m.position LIMIT ?", (*at, around))

    def counts(self) -> dict[str, int]:
        return self.store.query(
            "SELECT (SELECT COUNT(*) FROM wa_message) messages,"
            " (SELECT COUNT(*) FROM wa_media WHERE state<>'skipped' AND (state<>'present' OR link<>'named')) problems,"
            " (SELECT COUNT(*) FROM wa_media WHERE transcript_status='pending') pending,"
            " (SELECT COUNT(*) FROM wa_media WHERE transcript_status='failed') failed,"
            " (SELECT COUNT(*) FROM wa_suggestion WHERE status='new') suggestions")[0]

    def accept(self, id: str) -> dict[str, Any]:
        """Turn a suggestion into a task that points back to its message. Only the title and date sync."""
        with self.store.transaction():
            row = self.store.query("SELECT s.*, m.sent_at FROM wa_suggestion s JOIN wa_message m ON m.id=s.message_id "
                                   "WHERE s.id=?", (id,))[0]
            task = self.store.create(
                "task", title=row["title"], due=row["due"], source="whatsapp", source_ref=f"whatsapp:{row['message_id']}",
                source_time=iso(datetime.fromisoformat(row["sent_at"]).astimezone(timezone.utc)))
            self.store.db.execute("UPDATE wa_suggestion SET status='added', task_id=? WHERE id=?", (task["id"], id))
            self.store.log("action", f"You added a task from WhatsApp: {task['title']}")
        return task

    def dismiss(self, id: str) -> None:
        with self.store.transaction():
            self.store.db.execute("UPDATE wa_suggestion SET status='dismissed' WHERE id=?", (id,))


BETTER = {"missing": 0, "omitted": 0, "failed": 0, "skipped": 1, "present": 2}


def _take(candidates: list[dict], kind: str, filename: str) -> dict | None:
    """The stored copy of this message. Each stored message is matched at most once per import."""
    if kind == "media" and filename:
        same = next((c for c in candidates if c["filename"] and _stable(c["filename"]) == _stable(filename)), None)
        old = same or next((c for c in candidates if not c["filename"]), None)
    else:
        old = candidates[0] if candidates else None
    if old:
        candidates.remove(old)
    return old


def _stable(filename: str) -> str:
    """iPhone exports number files from the start of each export, so that number isn't part of the name."""
    return re.sub(r"^\d{8}-(?=[A-Z]+-\d{4}-)", "", filename)
