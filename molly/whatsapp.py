"""Imports official WhatsApp chat exports, and searches them.

An export is a ZIP or folder holding one text file and, optionally, its media. Nothing
here is synced or sent anywhere: chats, media copies and transcripts stay in the local
database and data folder. File names inside an export are never used as paths.
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import uuid
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Callable

from .control import Stopped, StopControl, Token
from .store import Store, iso, now_iso
from .when import parse_when

log = logging.getLogger(__name__)
MAX_FILE, MAX_TOTAL, MAX_TEXT = 2_000_000_000, 20_000_000_000, 200_000_000
NOTE_LIMIT_S = 60 * 60
MARKS = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\ufeff\u2068\u2069"))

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
KINDS = {"image": "jpg jpeg png gif heic", "video": "mp4 mov 3gp mkv", "audio": "ogg oga m4a mp3 aac wav amr flac",
         "voice": "opus", "sticker": "webp", "contact": "vcf"}
KIND_OF = {ext: kind for kind, exts in KINDS.items() for ext in exts.split()}
SPOKEN = ("voice", "audio")
NAMED = [re.compile(p, re.I) for p in (r"^WhatsApp Chat with (.+)$", r"^WhatsApp Chat - (.+)$")]
MEDIA_DATE = re.compile(r"(?<!\d)(20\d\d)-?(\d\d)-?(\d\d)(?:-(\d\d)-(\d\d)-(\d\d))?(?!\d)")


class ImportProblem(Exception):
    """An export that can't be read, explained for the user."""


# Reading an export
@dataclass
class Entry:
    name: str  # the file name only, never its folder
    size: int
    open: Callable[[], BinaryIO]


@dataclass
class Message:
    sent_at: str = ""  # local time with no zone, because exports don't say which zone they use
    sender: str = ""
    text: str = ""
    kind: str = "text"  # text | media | system
    filename: str = ""
    media_kind: str = ""
    parts: tuple = ()

    @property
    def key(self) -> str:
        """Equal for the same message in overlapping exports. Media ignores the file name, because
        an export made without media doesn't have one."""
        body = "\0media" if self.kind == "media" else " ".join(self.text.split())
        return hashlib.sha256(f"{self.sent_at[:16]}|{self.sender}|{body}".encode()).hexdigest()[:32]


@dataclass
class Export:
    name: str
    named: bool  # the export says which chat it is, rather than us guessing from the file name
    messages: list[Message]
    files: dict[str, Entry]
    notes: list[str] = field(default_factory=list)


def media_kind(filename: str) -> str:
    if filename.upper().startswith("PTT-"):
        return "voice"
    kind = KIND_OF.get(filename.rpartition(".")[2].lower(), "document")
    return "voice" if kind == "audio" and "-AUDIO-" in filename.upper() else kind


def _entries(path: Path) -> tuple[list[Entry], Callable[[], None]]:
    if path.is_dir():
        found = [Entry(p.name, p.stat().st_size, lambda p=p: open(p, "rb"))
                 for p in sorted(path.rglob("*")) if p.is_file() and not p.is_symlink()]
        return found, lambda: None
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ImportProblem("This file isn't a readable ZIP. Export the chat again, or choose the extracted folder.") from exc
    infos = [i for i in archive.infolist() if not i.is_dir()]
    if any(i.flag_bits & 1 for i in infos):
        archive.close()
        raise ImportProblem("This ZIP has a password. Extract it first, then import the folder.")
    return [Entry(PurePosixPath(i.filename.replace("\\", "/")).name, i.file_size, lambda i=i: archive.open(i))
            for i in infos], archive.close


def _read(entry: Entry, limit: int) -> bytes:
    with entry.open() as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ImportProblem(f"{entry.name} is too large to read.")
    return data


def read_exports(path: Path) -> tuple[list[Export], Callable[[], None]]:
    """Every chat in a ZIP or folder. Call the returned function once the files are finished with."""
    entries, close = _entries(path)
    try:
        if sum(e.size for e in entries) > MAX_TOTAL:
            raise ImportProblem("This export is larger than 20 GB, so it was not opened.")
        exports, files = [], {}
        for entry in entries:
            if entry.name.lower().endswith(".txt"):
                text = _read(entry, MAX_TEXT).decode("utf-8-sig", errors="replace")
                messages, notes = parse(text)
                if messages:
                    name, named = _chat_name(entry.name, path)
                    exports.append(Export(name, named, messages, files, notes))
                    continue
            files.setdefault(entry.name, entry)
        if not exports:
            raise ImportProblem("There is no WhatsApp chat text in here. In WhatsApp, open the chat and use "
                                "More > Export chat, then choose the ZIP it makes.")
        for export in exports:
            _find_media(export)
        return exports, close
    except BaseException:
        close()
        raise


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


class _Work(Token):
    """Cancelled by Molly's Stop, or by the import's own Stop button."""

    def __init__(self, control: StopControl):
        super().__init__(control, control.epoch)
        self.stopped = False

    @property
    def cancelled(self) -> bool:
        return self.stopped or self._control.stopped  # stopping one spoken reply doesn't end an import


class WhatsApp:
    """Runs one import or transcription batch at a time. Emits: whatsapp {stage, text, done, total}."""

    def __init__(self, store: Store, folder: Path, control: StopControl, emit: Callable[[str, dict[str, Any]], None],
                 transcribe: Callable[[Path, Token], tuple[float, Transcript]]):
        self.store, self.folder, self.control, self.emit, self._hear = store, folder, control, emit, transcribe
        self._busy = threading.Lock()
        self._work: _Work | None = None
        with store.transaction():
            store.db.execute("UPDATE wa_import SET status='interrupted', finished_at=? WHERE status='running'", (now_iso(),))

    @property
    def busy(self) -> bool:
        return self._busy.locked()

    def start_import(self, path: Path) -> bool:
        return self._start(lambda token: (self.import_export(path, token), self.transcribe_pending(token)))

    def cancel(self) -> None:
        if self._work:
            self._work.stopped = True

    def start_transcribing(self, retry: bool = False) -> bool:
        if retry:
            with self.store.transaction():
                self.store.db.execute("UPDATE wa_media SET transcript_status='pending' WHERE transcript_status='failed'")
        return self._start(self.transcribe_pending)

    def _start(self, work: Callable[[Token], Any]) -> bool:
        if self.control.stopped or not self._busy.acquire(blocking=False):
            return False
        token = self._work = _Work(self.control)

        def run() -> None:
            stage, text = "done", ""
            try:
                work(token)
            except Stopped:
                stage, text = "stopped", "Stopped. What was already imported is kept."
            except ImportProblem as exc:
                stage, text = "error", str(exc)
            except Exception as exc:
                log.exception("WhatsApp work failed")
                stage, text = "error", f"The import failed: {exc}"
            finally:
                self._busy.release()
                self.emit("whatsapp", {"stage": stage, "text": text, "done": 0, "total": 0})
        threading.Thread(target=run, name="whatsapp", daemon=True).start()
        return True

    def _progress(self, stage: str, text: str, done: int = 0, total: int = 0) -> None:
        self.emit("whatsapp", {"stage": stage, "text": text, "done": done, "total": total})

    def import_export(self, path: Path, token: Token) -> list[dict[str, Any]]:
        id = str(uuid.uuid4())
        self._progress("reading", f"Reading {path.name}…")
        with self.store.transaction():
            self.store.db.execute("INSERT INTO wa_import (id, source, started_at, status) VALUES (?,?,?,'running')",
                                  (id, path.name, now_iso()))
        try:
            exports, close = read_exports(path)
            try:
                results = []
                for n, export in enumerate(exports):
                    part = id if n == 0 else str(uuid.uuid4())
                    if n:
                        with self.store.transaction():
                            self.store.db.execute("INSERT INTO wa_import (id, source, started_at, status) "
                                                  "VALUES (?,?,?,'running')", (part, path.name, now_iso()))
                    results.append(self._import_chat(part, export, token, link_loose=len(exports) == 1))
            finally:
                close()
        except BaseException as exc:
            status = "stopped" if isinstance(exc, Stopped) else "failed"
            with self.store.transaction():
                self.store.db.execute("UPDATE wa_import SET status=?, finished_at=?, note=? WHERE id=? OR status='running'",
                                      (status, now_iso(), "" if status == "stopped" else str(exc), id))
            raise
        added = sum(r["added"] for r in results)
        # The chat's name is left out, because activity syncs to the phone and chats must not.
        self.store.log("action", f"Imported a WhatsApp chat: {added} new messages")
        return results

    def _import_chat(self, id: str, export: Export, token: Token, link_loose: bool) -> dict[str, Any]:
        saved: dict[str, dict[str, Any]] = {}
        for n, (name, entry) in enumerate(export.files.items()):
            token.check()
            self._progress("copying", f"Copying media, {n + 1} of {len(export.files)}", n, len(export.files))
            saved[name] = self._keep(entry, token)
        self._progress("saving", "Saving messages and checking for duplicates…")
        token.check()
        with self.store.transaction():
            return self._save(id, export, saved, link_loose)

    def _keep(self, entry: Entry, token: Token) -> dict[str, Any]:
        """Copy one file under a name made from its contents, so the same file is stored once."""
        suffix = re.sub(r"[^a-z0-9.]", "", Path(entry.name).suffix.lower())[:10]
        self.folder.mkdir(parents=True, exist_ok=True)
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
        except (OSError, zipfile.BadZipFile, EOFError, NotImplementedError, zlib.error) as exc:
            log.warning("Could not copy an attachment: %s", exc)
            return {"state": "failed", "note": "This file is damaged in the export, so it could not be copied."}
        finally:
            partial.unlink(missing_ok=True)

    def _find_chat(self, export: Export) -> tuple[str, str]:
        rows = self.store.query("SELECT id FROM wa_chat WHERE name=? COLLATE NOCASE", (export.name,))
        keys = list(dict.fromkeys(m.key for m in export.messages if m.kind == "text" and len(m.text) > 3))[:3000]
        shared: dict[str, int] = {}
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            for row in self.store.query(f"SELECT chat_id, COUNT(DISTINCT match_key) n FROM wa_message WHERE match_key IN "
                                        f"({','.join('?' * len(part))}) GROUP BY chat_id", part):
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
        self.store.db.execute("INSERT INTO wa_chat VALUES (?,?,?)", (id, export.name, now_iso()))
        return id, "" if export.named else "The export doesn't name the chat, so its file name was used."

    def _save(self, import_id: str, export: Export, saved: dict[str, dict], link_loose: bool) -> dict[str, Any]:
        db, notes = self.store.db, list(export.notes)
        chat_id, note = self._find_chat(export)
        notes += [note] if note else []
        known: dict[str, list[dict]] = {}
        for row in self.store.query(
                "SELECT m.id, m.match_key, d.id media_id, d.filename, d.state FROM wa_message m "
                "LEFT JOIN wa_media d ON d.message_id=m.id WHERE m.chat_id=? ORDER BY m.position", (chat_id,)):
            known.setdefault(row["match_key"], []).append(row)
        position = self.store.query("SELECT COALESCE(MAX(position),0) n FROM wa_message WHERE chat_id=?", (chat_id,))[0]["n"]
        added = duplicates = recovered = 0
        used: set[str] = set()
        for message in export.messages:
            old = _take(known.get(message.key, []), message)
            file = saved.get(message.filename)
            if message.filename:
                used.add(message.filename)
            if old:
                duplicates += 1
                if message.kind == "media" and file and file["state"] == "present" and old["state"] != "present":
                    self._set_file(old["media_id"], message.filename, media_kind(message.filename), file, "named", "")
                    recovered += 1
                continue
            position += 1
            added += 1
            id = str(uuid.uuid4())
            db.execute("INSERT INTO wa_message VALUES (?,?,?,?,?,?,?,?,?)",
                       (id, chat_id, import_id, position, message.sent_at, message.sender, message.kind,
                        message.text, message.key))
            if message.text and message.kind != "system":
                db.execute("INSERT INTO wa_fts VALUES (?,?,NULL,?)", (message.text, id, chat_id))
                self._suggest(chat_id, id, None, message.text, message.sent_at)
            if message.kind == "media":
                media_id = str(uuid.uuid4())
                state = "missing" if message.filename else "omitted"
                db.execute("INSERT INTO wa_media (id, chat_id, message_id, kind, filename, state, link, note) "
                           "VALUES (?,?,?,?,?,?,?,?)",
                           (media_id, chat_id, id, message.media_kind, message.filename, state, "none",
                            "The export mentions this file but doesn't contain it." if message.filename
                            else "WhatsApp left this out of the export."))
                if file:
                    self._set_file(media_id, message.filename, message.media_kind, file, "named", "")
        loose = {n: f for n, f in saved.items() if n not in used and f["state"] == "present"}
        guessed = self._link_loose(chat_id, loose, link_loose)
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

    def _set_file(self, media_id: str, filename: str, kind: str, file: dict[str, Any], link: str, note: str) -> None:
        present = file["state"] == "present"
        self.store.db.execute(
            "UPDATE wa_media SET filename=?, kind=?, path=?, sha256=?, size=?, state=?, link=?, note=?, "
            "transcript_status=? WHERE id=?",
            (filename, kind, file.get("path", ""), file.get("sha256", ""), file.get("size", 0), file["state"], link,
             note or file.get("note", ""), "pending" if present and kind in SPOKEN else "none", media_id))

    def _link_loose(self, chat_id: str, loose: dict[str, dict], allowed: bool) -> int:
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
                               "Matched by date only, so it may belong to a different message.")
                guessed += 1
                continue
            media_id = str(uuid.uuid4())
            self.store.db.execute("INSERT INTO wa_media (id, chat_id, kind, state, link) VALUES (?,?,?,'present','none')",
                                  (media_id, chat_id, media_kind(name)))
            self._set_file(media_id, name, media_kind(name), file, "none",
                           "In the export, but no message mentions it, so its sender and time are unknown.")
        return guessed

    def _suggest(self, chat_id: str, message_id: str, media_id: str | None, text: str, sent_at: str) -> None:
        for task in find_tasks(text, sent_at):
            self.store.db.execute(
                "INSERT OR IGNORE INTO wa_suggestion (id, chat_id, message_id, media_id, kind, title, due) "
                "VALUES (?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), chat_id, message_id, media_id, task["kind"], task["title"], task["due"]))

    def transcribe_pending(self, token: Token) -> int:
        rows = self.store.query("SELECT d.*, m.sent_at FROM wa_media d LEFT JOIN wa_message m ON m.id=d.message_id "
                                "WHERE d.transcript_status='pending' ORDER BY m.sent_at")
        for n, row in enumerate(rows):
            token.check()
            self._progress("transcribing", f"Transcribing voice notes, {n + 1} of {len(rows)}", n, len(rows))
            try:
                seconds, heard = self._hear(self.folder / row["path"], token)
                status = "empty" if not heard.text else "unsure" if heard.unsure else "done"
            except Stopped:
                raise
            except Exception as exc:
                log.warning("Could not transcribe a voice note: %s", exc)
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
        return self.store.query("SELECT i.*, c.name chat FROM wa_import i LEFT JOIN wa_chat c ON c.id=i.chat_id "
                                "ORDER BY i.started_at DESC LIMIT 50")

    def media(self, spoken: bool) -> list[dict[str, Any]]:
        where = ("d.kind IN ('voice','audio') AND d.state='present'" if spoken
                 else "d.state<>'present' OR d.link<>'named'")
        return self.store.query(
            "SELECT d.*, c.name chat, m.sender, m.sent_at FROM wa_media d JOIN wa_chat c ON c.id=d.chat_id "
            f"LEFT JOIN wa_message m ON m.id=d.message_id WHERE {where} ORDER BY m.sent_at DESC LIMIT 500")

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
            " (SELECT COUNT(*) FROM wa_media WHERE state<>'present' OR link<>'named') problems,"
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


def _take(candidates: list[dict], message: Message) -> dict | None:
    """The stored copy of this message. Each stored message is matched at most once per import."""
    if message.kind == "media" and message.filename:
        same = next((c for c in candidates if c["filename"] and _stable(c["filename"]) == _stable(message.filename)), None)
        old = same or next((c for c in candidates if not c["filename"]), None)
    else:
        old = candidates[0] if candidates else None
    if old:
        candidates.remove(old)
    return old


def _stable(filename: str) -> str:
    """iPhone exports number files from the start of each export, so that number isn't part of the name."""
    return re.sub(r"^\d{8}-(?=[A-Z]+-\d{4}-)", "", filename)
