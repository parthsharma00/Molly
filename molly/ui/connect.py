"""Two pages about things outside this computer: imported chats, and the phone."""
from __future__ import annotations

import io
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QVBoxLayout,
    QWidget)

from ..assistant import Assistant
from ..link import PAIRING_S, Link
from ..store import parse_iso
from ..sync import resolve_conflict
from ..whatsapp import SOURCES, WhatsApp
from ..when import friendly
from .pages import Page, ScrollList, button, label

OPENABLE = ("voice", "audio", "image", "video")


def _local(text: str | None) -> str:
    """A chat message's time, which is already local."""
    return f"{datetime.fromisoformat(text):%d %b %Y, %H:%M}" if text else "time unknown"


def _who(row: dict[str, Any]) -> str:
    """Sender, chat and time. A chat with one person has that person's name, so it isn't repeated."""
    sender = row["sender"] or "Sender unknown"
    return f"{sender}{'' if sender == row['chat'] else ' in the chat ' + row['chat']}, {_local(row['sent_at'])}"


def _utc(text: str | None) -> str:
    return f"{parse_iso(text).astimezone():%d %b, %H:%M}" if text else "never"


class Row(QFrame):
    def __init__(self, title: str, lines: list[tuple[str, str]], actions: list[QWidget] = ()):
        super().__init__(objectName="row")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 11, 8, 11)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(label(title, wrap=True))
        for line, style in lines:
            if line:
                text.addWidget(label(line, style, wrap=True))
        row.addLayout(text, 1)
        for action in actions:
            row.addWidget(action, 0, Qt.AlignmentFlag.AlignTop)


class ContextDialog(QDialog):
    """The messages around one message, so a task or result can be checked against the chat."""

    def __init__(self, parent: QWidget, app: WhatsApp, message_id: str):
        super().__init__(parent)
        self.setWindowTitle("In the chat")
        self.setMinimumSize(520, 420)
        rows = ScrollList(10)
        for m in app.message(message_id):
            body = m["text"]
            if m["kind"] == "media":
                body = "\n".join(filter(None, [f"[{m['media_kind']}] {m['filename']}{' (skipped)' if m['state'] == 'skipped' else ''}".strip(), body,
                                               f"“{m['transcript']}”" if m["transcript"] else ""]))
            bubble = label(body, "hers" if m["id"] != message_id else "reminder", wrap=True)
            rows.add(label(f"{m['sender'] or 'Sender unknown'}, {_local(m['sent_at'])}", "dim"))
            rows.add(bubble)
        box = QVBoxLayout(self)
        box.addWidget(rows, 1)
        box.addWidget(button("Close", self.accept), 0, Qt.AlignmentFlag.AlignRight)


class WorkPage(Page):
    """A page that starts slow work on the imported chats, and shows how it is going."""

    def __init__(self, assistant: Assistant, app: WhatsApp):
        super().__init__(assistant)
        self.app = app
        self.stop_button = button("Stop", app.cancel)
        self.progress = QProgressBar(textVisible=False)
        self.status = label("", "dim", wrap=True)
        self.status.hide()

    def _add_progress(self) -> None:
        row = QHBoxLayout()
        row.addWidget(self.progress, 1)
        row.addWidget(self.stop_button)
        self.box.addLayout(row)
        self.box.addWidget(self.status)

    def _begin(self, started: bool) -> None:
        if started:
            self._show_busy(True)
        else:
            self._say("Molly is paused. Press Resume first." if self.assistant.control.stopped
                      else "Molly is still busy with your chats. Wait for that to finish, or press Stop.", "overdue")

    def _show_busy(self, busy: bool) -> None:
        self.stop_button.setVisible(busy)
        self.progress.setVisible(busy)

    def _say(self, text: str, style: str = "dim") -> None:
        self.status.setObjectName(style)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def on_progress(self, data: dict[str, Any]) -> None:
        running = data["stage"] not in ENDED
        self._show_busy(running)
        self.progress.setMaximum(data["total"])  # 0 shows a moving bar
        self.progress.setValue(data["done"])
        self._say(self._summary() if data["stage"] == "done" and not data["text"] else data["text"],
                  "overdue" if data["stage"] == "error" else "dim")
        if self.isVisible() and (not running or data["stage"] == "transcribing"):
            self.refresh()

    def _summary(self) -> str:
        return "Finished."


ENDED = ("done", "error", "stopped", "choose", "deleted", "learned")


class ChatsPage(WorkPage):
    VIEWS = ("Imports", "Voice notes", "Attachments", "Possible tasks")

    def __init__(self, assistant: Assistant, app: WhatsApp):
        super().__init__(assistant, app)
        self.view, self.ticked = 0, set()
        self.search = QLineEdit(placeholderText="Search messages and voice notes", clearButtonEnabled=True)
        self.search.setFixedWidth(290)
        self._typing = QTimer(self, singleShot=True, interval=200)
        self._typing.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda _: self._typing.start())
        top = QHBoxLayout()
        top.addWidget(label("Imported chats", "title"))
        top.addStretch()
        top.addWidget(self.search)
        self.box.addLayout(top)
        self.box.addWidget(label("Import chats exported from WhatsApp or Instagram. Chats, voice notes and transcripts stay on "
                                 "this computer and are never sent to your phone.", "dim", wrap=True))
        self.zip_button = button("Import ZIP…", self._choose_zip, "primary")
        self.folder_button = button("Import folder…", self._choose_folder)
        self.pictures = QCheckBox("Also copy photos, videos and stickers")
        bar = QHBoxLayout()
        for b in (self.zip_button, self.folder_button, self.pictures):
            bar.addWidget(b)
        bar.addStretch()
        self.box.addLayout(bar)
        self._add_progress()
        self.learned = QFrame(objectName="notice")
        row = QHBoxLayout(self.learned)
        row.addWidget(label("The style Molly learned from imported chats still exists.", wrap=True), 1)
        for text, action in (("Learn again from what is left", self._learn_again), ("Delete it", self._delete_learned), ("Keep it", lambda: None)):
            row.addWidget(button(text, lambda action=action: (self.learned.hide(), action())))
        self.learned.hide()
        self.box.addWidget(self.learned)
        self.tabs = []
        tabs = QHBoxLayout()
        for i in range(len(self.VIEWS)):
            b = button("", lambda i=i: self.show_view(i), "seg")
            b.setCheckable(True)
            self.tabs.append(b)
            tabs.addWidget(b)
        tabs.addStretch()
        self.box.addLayout(tabs)
        self.list = ScrollList(6)
        self.box.addWidget(self.list, 1)
        self._show_busy(False)

    def show_view(self, index: int) -> None:
        self.view = index
        self.search.clear()
        self.refresh()

    def find(self, text: str) -> None:
        self.search.setText(text)

    def _choose_zip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a WhatsApp or Instagram export", str(Path.home() / "Downloads"), "ZIP files (*.zip)")
        self.start(path)

    def _choose_folder(self) -> None:
        self.start(QFileDialog.getExistingDirectory(self, "Choose an extracted export", str(Path.home() / "Downloads")))

    def start(self, path: str) -> None:
        if path:
            self.ticked = set()
            self._begin(self.app.start_import(Path(path), self.pictures.isChecked()))

    def _show_busy(self, busy: bool) -> None:
        super()._show_busy(busy)
        self.zip_button.setEnabled(not busy)
        self.folder_button.setEnabled(not busy)

    def _summary(self) -> str:
        latest = next(iter(self.app.imports()), None)
        return (f"Finished {latest['chat']}: {latest['added']} new messages, {latest['duplicates']} already here."
                if latest and latest["status"] == "done" else "Finished.")

    def refresh(self) -> None:
        counts, text = self.app.counts(), self.search.text().strip()
        numbers = ("", counts["pending"] + counts["failed"], counts["problems"], counts["suggestions"])
        choosing = bool(self.app.found)
        for i, b in enumerate(self.tabs):
            b.setText(self.VIEWS[i] + (f" ({numbers[i]})" if numbers[i] else ""))
            b.setChecked(i == self.view and not text)
            b.setVisible(not choosing)
        self.search.setPlaceholderText("Search these conversations" if choosing else "Search messages and voice notes")
        self.list.clear()
        if choosing:
            self._choose(text)
        elif text:
            self._results(text)
        else:
            (self._imports, self._voice_notes, self._attachments, self._suggestions)[self.view]()

    def on_progress(self, data: dict[str, Any]) -> None:
        super().on_progress(data)
        if data["stage"] == "deleted":
            self.learned.setVisible(self.assistant.persona.profile is not None)

    def _learn_again(self) -> None:
        from .personality import learn
        self._begin(learn(self.app, self.assistant.persona))

    def _delete_learned(self) -> None:
        self.assistant.persona.delete()
        self._say("Deleted what Molly had learned.")

    # Choosing what to keep from an Instagram export
    def _choose(self, text: str) -> None:
        self._empty(f"This export holds {len(self.app.found)} conversations. Tick the ones to import. Nothing from the others is kept.")
        self.import_button = button("", self._import_ticked, "primary")
        bar = QWidget()
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 6, 0, 6)
        row.addWidget(self.import_button)
        row.addWidget(button("Cancel", self._forget_found))
        row.addStretch()
        self.list.add(bar)
        for f in self.app.found:
            if text.lower() not in " ".join([f.name, *f.people]).lower():
                continue
            box = QCheckBox(f.name.replace("&", "&&"), checked=f.id in self.ticked)
            box.toggled.connect(lambda on, id=f.id: self._tick(id, on))
            notes = f", {f.notes} voice note{'s' if f.notes != 1 else ''}" if f.notes else ""
            self.list.add(box)
            detail = label(f"{', '.join(f.people[:6])}{' and others' if len(f.people) > 6 else ''}. {f.messages:,} "
                           f"message{'s' if f.messages != 1 else ''}{notes}{'. Imported before' if f.known else ''}", "dim", wrap=True)
            detail.setContentsMargins(26, 0, 0, 10)
            self.list.add(detail)
        self._count_ticked()

    def _tick(self, id: str, on: bool) -> None:
        (self.ticked.add if on else self.ticked.discard)(id)
        self._count_ticked()

    def _count_ticked(self) -> None:
        n = len(self.ticked)
        self.import_button.setText(f"Import {n} conversation{'s' if n != 1 else ''}")
        self.import_button.setEnabled(n > 0)

    def _import_ticked(self) -> None:
        self.search.clear()
        self._begin(self.app.start_import(self.app.found_in, self.pictures.isChecked(), sorted(self.ticked)))
        QTimer.singleShot(0, self.refresh)

    def _forget_found(self) -> None:
        self.app.found, self.ticked = [], set()
        self._say("Nothing was imported.")
        QTimer.singleShot(0, self.refresh)

    def _delete(self, import_id: str | None) -> None:
        what = ("Delete every imported chat, with its files, transcripts and suggested tasks?" if import_id is None else
                "Delete this import, with its files, transcripts and suggested tasks? Messages that later imports repeated are kept "
                "with this one, so import those again afterwards.")
        if QMessageBox.question(self, "Delete imported chats", f"{what} Your original export isn't touched, and tasks you added stay. "
                                "Older copies remain in Molly's backups folder until you delete them or they are replaced.") \
                == QMessageBox.StandardButton.Yes:
            self._begin(self.app.start_removing(import_id))

    def _empty(self, text: str) -> None:
        self.list.add(label(text, "dim", wrap=True))

    def _context(self, message_id: str | None) -> list[QWidget]:
        return [button("Show in chat", lambda: ContextDialog(self, self.app, message_id).exec(), "quiet")] if message_id else []

    def _results(self, text: str) -> None:
        rows = self.app.search(text)
        for r in rows:
            where = _who(r)
            spoken = f"Voice note, {r['filename']}" if r["media_id"] else ""
            unsure = "Not sure of these words, so listen to check." if r["transcript_status"] == "unsure" else ""
            self.list.add(Row(" ".join(r["text"].split())[:400], [(where, "dim"), (spoken, "dim"), (unsure, "overdue")],
                              self._file(r["media_id"]) + self._context(r["message_id"])))
        if not rows:
            self._empty("Nothing matches in your imported chats.")

    def _imports(self) -> None:
        rows = self.app.imports()
        for r in rows:
            state = {"running": "Running", "done": "", "failed": "Failed", "stopped": "Stopped before it finished. Import "
                     "it again to continue", "interrupted": "Molly closed before this finished. Import it again"}[r["status"]]
            numbers = f"{r['messages']} messages: {r['added']} new, {r['duplicates']} already here" if r["status"] == "done" else ""
            app = f"{SOURCES[r['app']]}, " if r["app"] else ""
            self.list.add(Row(r["chat"] or r["source"], [
                (f"{app}{r['source']}, imported {_utc(r['started_at'])}", "dim"), (numbers, "dim"),
                (state, "overdue"), (r["note"], "overdue" if r["status"] == "failed" else "dim")],
                [button("Delete", lambda id=r["id"]: self._delete(id), "quiet")] if r["status"] != "running" else []))
        if rows:
            self.list.add(button("Delete everything imported…", lambda: self._delete(None), "quiet"))
        else:
            self._empty("Nothing imported yet. For WhatsApp, open a chat on your phone, then More > Export chat > Include "
                        "media. For Instagram, export your information and include Messages. Copy the ZIP here and import it.")

    def _file(self, media_id: str | None) -> list[QWidget]:
        row = self.store.query("SELECT kind, path, filename FROM wa_media WHERE id=? AND state='present'", (media_id,)) if media_id else []
        if not row:
            return []
        path = self.app.folder / row[0]["path"]
        # Other file types could run a program, so those are only shown in their folder.
        if row[0]["kind"] in OPENABLE or path.suffix == ".pdf":
            return [button("Play" if row[0]["kind"] in ("voice", "audio") else "Open", lambda: os.startfile(path), "quiet")]
        return [button("Show file", lambda: subprocess.Popen(["explorer", "/select,", str(path)]), "quiet")]

    def _voice_notes(self) -> None:
        counts = self.app.counts()
        if not self.app.busy and (counts["pending"] or counts["failed"]):
            bar = QWidget()
            row = QHBoxLayout(bar)
            row.setContentsMargins(0, 6, 0, 6)
            if counts["pending"]:
                row.addWidget(button(f"Transcribe {counts['pending']} waiting", lambda: self._begin(self.app.start_transcribing())))
            if counts["failed"]:
                row.addWidget(button(f"Try {counts['failed']} failed again", lambda: self._begin(self.app.start_transcribing(True))))
            row.addStretch()
            self.list.add(bar)
        rows = self.app.media(spoken=True)
        for r in rows:
            status = {"pending": ("Waiting to be transcribed", "dim"), "failed": ("Could not be read. The file may be damaged", "overdue"),
                      "empty": ("No speech found", "dim"), "unsure": ("Not sure of these words, so listen to check", "overdue"),
                      "done": ("", "dim")}[r["transcript_status"]]
            length = f", {int(r['seconds']) // 60}:{int(r['seconds']) % 60:02}" if r["seconds"] else ""
            self.list.add(Row(r["transcript"] or r["filename"], [
                (_who(r) + length, "dim"), status,
                (r["note"], "overdue")], self._file(r["id"]) + self._context(r["message_id"])))
        if not rows:
            self._empty("No voice notes yet. Choose Include media when you export a chat.")

    def _attachments(self) -> None:
        rows, left = self.app.media(spoken=False), self.app.skipped()
        for r in left:
            self.list.add(Row(f"{r['n']:,} {r['kind']}{'s' if r['n'] != 1 else ''} skipped", [
                (f"In the chat {r['chat']}, {(r['size'] or 0) / 1e6:,.0f} MB. To copy them, tick “Also copy photos, videos and "
                 "stickers” and import the export again.", "dim")]))
        self._empty("Attachments that are missing, or that could not be matched to a message with certainty." if rows
                    else "Every imported attachment was found and matched.")
        for r in rows:
            name = {"missing": "Missing", "omitted": "Not included in the export", "failed": "Could not be copied",
                    "present": "Uncertain match" if r["link"] == "guessed" else "Not linked to a message"}[r["state"]]
            kind = "attachment" if r["kind"] == "unknown" else r["kind"]
            self.list.add(Row(r["filename"] or f"A {kind} with no file name".replace("A a", "An a").replace("A i", "An i"), [
                (name, "overdue"), (_who(r), "dim"),
                (r["note"], "dim")], self._file(r["id"]) + self._context(r["message_id"])))

    def _suggestions(self) -> None:
        rows = self.app.suggestions()
        self._empty("Found by wording alone, so check each one. Nothing is added until you press Add task. Added tasks sync "
                    "to your phone, but the chat doesn't." if rows else "No possible tasks waiting.")
        for r in rows:
            what = f"{r['sender']} {'asked' if r['kind'] == 'request' else 'said they would'}"
            due = f", {friendly(r['due'])}" if r["due"] else ""
            spoken = "Voice note: " if r["media_id"] else ""
            self.list.add(Row(r["title"] + due, [
                (f"{spoken}“{' '.join(r['quote'].split())[:240]}”", ""),
                (f"{what}, in the chat {r['chat']}, {_local(r['sent_at'])}", "dim")],
                [button("Add task", lambda id=r["id"]: self._decide(self.app.accept, id)),
                 button("Dismiss", lambda id=r["id"]: self._decide(self.app.dismiss, id), "quiet"),
                 *self._context(r["message_id"])]))

    def _decide(self, action, id: str) -> None:
        action(id)
        QTimer.singleShot(0, lambda: self.assistant.emit("changed", {}))


FIELDS = {"title": "title", "notes": "notes", "status": "status", "due": "due date", "due_at": "time", "text": "text",
          "repeat": "repeat", "deleted_at": "deleted"}


def describe_conflict(row: dict[str, Any], here: str) -> tuple[str, str]:
    """(what was kept, what the other edit said), in words."""
    def show(field: str, value: Any) -> str:
        if field == "deleted_at":
            return "deleted" if value else "not deleted"
        if field in ("due", "due_at"):
            return friendly(value) if value else "no date"
        return f"“{value}”" if value else "nothing"

    def side(key: str) -> str:
        pairs = json.loads(row["fields"]).items()
        return "; ".join(f"{FIELDS[f]} {show(f, p[key])}" for f, p in pairs if f in FIELDS)
    return (f"Kept from {'Windows' if row['kept_device'] == here else 'the phone'}: {side('kept')}",
            f"Other edit, from {'Windows' if row['other_device'] == here else 'the phone'}: {side('other')}")


class PhonePage(Page):
    def __init__(self, assistant: Assistant, link: Link, set_enabled):
        super().__init__(assistant)
        self.link, self.set_enabled = link, set_enabled
        self.box.addWidget(label("Phone", "title"))
        self.enabled = QCheckBox("Let my phone connect to this computer")
        self.enabled.clicked.connect(lambda on: (self.set_enabled(on), self.refresh()))
        self.box.addWidget(self.enabled)
        self.status = label("", "dim", wrap=True)
        self.box.addWidget(self.status)
        self.pair_button = button("Pair a phone", self._pair, "primary")
        self.copy_button = button("Copy pairing link", lambda: QApplication.clipboard().setText(self._code))
        row = QHBoxLayout()
        row.addWidget(self.pair_button)
        row.addWidget(self.copy_button)
        row.addStretch()
        self.box.addLayout(row)
        self.qr = QLabel()
        self.qr.setAccessibleName("Pairing code")
        self.box.addWidget(self.qr)
        self.qr_text = label("Scan this with your phone's camera and open the link in Molly. It works once and expires in "
                             f"{PAIRING_S // 60} minutes. Anyone who scans it can read your Molly data, so don't share it.",
                             "dim", wrap=True)
        self.box.addWidget(self.qr_text)
        self.list = ScrollList(6)
        self.box.addWidget(self.list, 1)
        self._code = ""
        self._timer = QTimer(self, interval=1000)
        self._timer.timeout.connect(self._tick)
        self._shown: Any = None

    def showEvent(self, event) -> None:
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _pair(self) -> None:
        import segno
        self._code = self.link.pairing_link()
        picture = io.BytesIO()
        segno.make(self._code, error="l").save(picture, kind="png", scale=4, border=4)
        pixmap = QPixmap()
        pixmap.loadFromData(picture.getvalue())
        self.qr.setPixmap(pixmap)
        self._tick()

    def _tick(self) -> None:
        state = (self.link.pairing, self.link.running, [(p["id"], p["last_seen"]) for p in self.link.peers()])
        if state != self._shown:
            self.refresh()

    def refresh(self) -> None:
        peers, running, pairing = self.link.peers(), self.link.running, self.link.pairing
        self._shown = (pairing, running, [(p["id"], p["last_seen"]) for p in peers])
        self.enabled.setChecked(running)
        where = [h for h in self.link_hosts() if not h.endswith(".local")] if running else []
        self.status.setText(f"On. Your phone can reach this computer at {', '.join(where) or 'no network yet'}, port "
                            f"{self.link.port}. If Windows asks, allow access on private networks." if running else
                            "Off. Nothing can connect. Your phone keeps working on its own.")
        self.pair_button.setVisible(running)
        self.pair_button.setText("Show a new code" if pairing else "Pair a phone")
        for widget in (self.qr, self.qr_text, self.copy_button):
            widget.setVisible(running and pairing)
        self.list.clear()
        self._section("Paired phones", [
            Row(p["name"], [(f"Last in touch {_utc(p['last_seen'])}, paired {_utc(p['paired_at'])}", "dim")],
                [button("Remove", lambda id=p["id"]: (self.link.unpair(id), self.refresh()), "quiet")]) for p in peers])
        self._section("Changed on both devices", [self._conflict(c) for c in self.store.conflicts()])
        jobs = self.store.query("SELECT * FROM job WHERE deleted_at IS NULL ORDER BY status NOT IN ('waiting','running'), "
                                "created_at DESC LIMIT 30")
        words = {"waiting": "Waiting", "running": "Working on it", "done": "Done", "failed": "Failed", "cancelled": "Cancelled"}
        paused = " until you press Resume" if self.assistant.control.stopped else ""
        self._section("Work from your phone", [
            Row(j["request"][:300], [(f"{words[j['status']]}{paused if j['status'] == 'waiting' else ''}, sent {_utc(j['created_at'])}",
                                      "overdue" if j["status"] == "failed" else "dim"),
                                     (j["result"][:300] if j["status"] == "failed" else "", "dim")]) for j in jobs])

    def link_hosts(self) -> list[str]:
        from ..link import addresses
        return addresses()

    def _section(self, heading: str, rows: list[QWidget]) -> None:
        if rows:
            title = label(heading, "section")
            title.setContentsMargins(0, 16, 0, 4)
            self.list.add(title)
            for row in rows:
                self.list.add(row)

    def _conflict(self, row: dict[str, Any]) -> Row:
        kept, other = describe_conflict(row, self.store.device_id)
        return Row(row["label"], [(kept, "dim"), (other, "dim")], [
            button("Keep", lambda: self._resolve(row["id"], False)),
            button("Use other edit", lambda: self._resolve(row["id"], True), "quiet")])

    def _resolve(self, id: str, use_other: bool) -> None:
        resolve_conflict(self.store, id, use_other)
        QTimer.singleShot(0, lambda: self.assistant.emit("changed", {}))
