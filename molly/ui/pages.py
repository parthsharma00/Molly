"""Chat, Today, Tasks, Memory and Activity, and the pieces every page uses."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea,
    QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..assistant import Assistant
from ..router import _reminder, _task
from ..school import describe_event
from ..store import parse_iso
from ..tools import today_view
from ..voice.audio import LOUD_DB, decibels, meter
from ..voice.hotkey import talk_key
from ..when import due_day, friendly, is_overdue, parse_when
from . import theme
from .approvals import Approvals
from .presence import appear, fold


def label(text: str, name: str = "", wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def button(text: str, action: Callable[[], Any], name: str = "") -> QPushButton:
    widget = QPushButton(text)
    widget.setObjectName(name)
    widget.clicked.connect(lambda: action())
    return widget


class LevelMeter(QWidget):
    """Microphone level on a decibel scale, with the loud enough part marked."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.db: float | None = None
        self.setMinimumSize(120, 14)
        self.setAccessibleName("Microphone level")
        self.setToolTip(f"Speech should reach the marked part: {LOUD_DB:.0f} dB or louder.")

    def show_level(self, rms: float) -> None:
        self.db = float(decibels(rms))
        self.update()

    def clear(self) -> None:
        self.db = None
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        width, height = self.width(), self.height()
        accent = QColor(self.palette().highlight().color())
        mark = int(width * meter(LOUD_DB))
        p.fillRect(0, 0, width, height, QColor(128, 128, 128, 50))
        zone = QColor(accent)
        zone.setAlpha(55)
        p.fillRect(mark, 0, width - mark, height, zone)
        if self.db is not None:
            if self.db < LOUD_DB:
                accent.setAlpha(130)
            p.fillRect(0, 3, int(width * meter(self.db)), height - 6, accent)
        p.fillRect(mark, 0, 2, height, self.palette().text().color())


class ScrollList(QScrollArea):
    """A vertical list of widgets that can be cleared and refilled."""

    def __init__(self, spacing: int = 0):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget(objectName="list")
        self.box = QVBoxLayout(inner)
        self.box.setContentsMargins(0, 0, 10, 0)
        self.box.setSpacing(spacing)
        self.box.addStretch()
        self.setWidget(inner)

    def add(self, item: QWidget) -> None:
        self.box.insertWidget(self.box.count() - 1, item)

    def clear(self) -> None:
        while self.box.count() > 1:
            widget = self.box.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()


class Page(QWidget):
    def __init__(self, assistant: Assistant):
        super().__init__(objectName="page")
        self.assistant, self.store = assistant, assistant.store
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(36, 28, 26, 22)
        self.box.setSpacing(12)

    def refresh(self) -> None: ...


# Chat
class Bubble(QWidget):
    def __init__(self, role: str, text: str, source: str = ""):
        super().__init__()
        self.role, self.text = role, text
        name = "mine" if role == "user" else "reminder" if source == "reminder" else "hers"
        self.label = QLabel(objectName=name)
        self.label.setTextFormat(Qt.TextFormat.PlainText if role == "user" else Qt.TextFormat.MarkdownText)
        self.label.setWordWrap(True)
        self.label.setOpenExternalLinks(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        if role == "user":
            row.addStretch(1)
            row.addWidget(self.label)
            if source == "voice":
                self.label.setToolTip("Spoken")
        else:
            row.addWidget(self.label, 6)
            row.addStretch(1)
        self.set_text(text)

    def set_text(self, text: str) -> None:
        self.text = text
        self.label.setText(text or "Thinking…")
        if self.role == "user":  # as wide as the text needs, up to a readable limit
            widest = max((self.label.fontMetrics().horizontalAdvance(line) for line in text.split("\n")), default=0)
            self.label.setFixedWidth(min(widest + 44, 460))


class Composer(QPlainTextEdit):
    send = Signal()

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Message")
        self.setTabChangesFocus(True)
        self.textChanged.connect(self._fit)
        self._fit()

    def _fit(self) -> None:
        lines = min(max(int(self.document().size().height()), 1), 6)
        policy = Qt.ScrollBarPolicy
        self.setVerticalScrollBarPolicy(policy.ScrollBarAsNeeded if lines == 6 else policy.ScrollBarAlwaysOff)
        self.setFixedHeight(lines * self.fontMetrics().lineSpacing() + 26)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send.emit()
        else:
            super().keyPressEvent(event)


class ChatPage(Page):
    refused = Signal()
    guide = Signal()

    def __init__(self, assistant: Assistant):
        super().__init__(assistant)
        self.live: Bubble | None = None
        self.bubbles: dict[str, Bubble] = {}
        self.search = QLineEdit(placeholderText="Search past conversations", clearButtonEnabled=True)
        self.search.textChanged.connect(self._search)
        top = QHBoxLayout()
        top.addWidget(label("Chat", "title"))
        top.addStretch()
        self.search.setFixedWidth(260)
        top.addWidget(self.search)
        top.addWidget(button("New chat", self.new_chat))
        self.box.addLayout(top)

        from .guide import Start  # it builds on this file
        self.start = Start(assistant)
        self.start.chosen.connect(self.suggest)
        self.start.guide.connect(self.guide)
        start = QScrollArea(widgetResizable=True, objectName="start")
        start.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        start.setWidget(self.start)
        self.log = ScrollList(14)
        self.results = QListWidget()
        self.results.setWordWrap(True)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.results.itemActivated.connect(self._open_result)
        self.results.itemClicked.connect(self._open_result)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.log)
        self.stack.addWidget(self.results)
        self.stack.addWidget(start)
        self.box.addWidget(self.stack, 1)
        self._follow = True
        bar = self.log.verticalScrollBar()
        bar.rangeChanged.connect(lambda _, top: bar.setValue(top) if self._follow else None)
        bar.valueChanged.connect(self._track_scroll)

        self.voicebar = QFrame(objectName="voicebar")
        row = QHBoxLayout(self.voicebar)
        row.setContentsMargins(12, 8, 12, 8)
        self.voice_text = label("")
        self.meter = LevelMeter()
        self.meter.setFixedWidth(160)
        row.addWidget(self.voice_text)
        row.addStretch()
        row.addWidget(self.meter)
        self.voicebar.hide()
        self.box.addWidget(self.voicebar)

        self.input = Composer()
        self.input.send.connect(self.submit)
        self.send_button = button("Send", self.submit, "primary")
        bottom = QHBoxLayout()
        bottom.addWidget(self.input, 1)
        bottom.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignBottom)
        self.box.addLayout(bottom)
        self.show_talk_key()
        self.load()

    def _track_scroll(self, value: int) -> None:
        self._follow = value >= self.log.verticalScrollBar().maximum() - 40

    def show_talk_key(self) -> None:
        config = self.assistant.config
        self.input.setPlaceholderText(
            f"Message Molly. Hold {talk_key(config)[0]} to talk." if config.push_to_talk else "Message Molly")
        self.start.refresh()

    def refresh(self) -> None:
        self.start.refresh()

    def suggest(self, text: str) -> None:
        """Put an example in the box, ready to change or send."""
        self.input.setPlainText(text)
        self.input.setFocus()
        self.input.moveCursor(QTextCursor.MoveOperation.End)

    def _show(self) -> None:
        self.stack.setCurrentIndex(1 if self.search.text().strip() else 0 if self.bubbles or self.live else 2)

    def load(self, focus: str | None = None) -> None:
        self.log.clear()
        self.bubbles, self.live, self._follow = {}, None, focus is None
        messages = self.store.messages(self.assistant.conversation_id)
        for message in messages:
            self._add(message)
        self._show()
        if focus in self.bubbles:
            QTimer.singleShot(50, lambda: focus in self.bubbles
                              and self.log.ensureWidgetVisible(self.bubbles[focus], 0, 120))

    def on_synced(self) -> None:
        """Show messages that arrived from the phone in the open conversation."""
        if not self.live and any(m["id"] not in self.bubbles
                                 for m in self.store.messages(self.assistant.conversation_id)):
            self.load()

    def _add(self, message: dict[str, Any]) -> Bubble:
        if not self.bubbles and not self.live:
            self.log.clear()
        self.bubbles[message["id"]] = bubble = Bubble(message["role"], message["text"], message["source"])
        self.log.add(bubble)
        return bubble

    def submit(self) -> None:
        text = self.input.toPlainText()
        if not text.strip():
            return
        self._follow = True
        if self.assistant.submit(text):
            self.input.clear()
        else:
            self.refused.emit()

    def new_chat(self) -> None:
        self.assistant.new_conversation()
        self.search.clear()
        self.load()
        self.input.setFocus()

    def _search(self, text: str) -> None:
        self._show()
        self.results.clear()
        if not text.strip():
            return
        found = self.store.search_messages(text)
        for m in found:
            who = "You" if m["role"] == "user" else "Molly"
            when = parse_iso(m["created_at"]).astimezone()
            item = QListWidgetItem(f"{who}, {when:%d %b %Y %H:%M}\n{' '.join(m['text'].replace('**', '').split())[:240]}")
            item.setData(Qt.ItemDataRole.UserRole, m)
            self.results.addItem(item)
        if not found:
            item = QListWidgetItem("No messages match.")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.results.addItem(item)

    def _open_result(self, item: QListWidgetItem) -> None:
        if message := item.data(Qt.ItemDataRole.UserRole):
            self.assistant.open_conversation(message["conversation_id"])
            self.search.clear()
            self.load(focus=message["id"])

    # Events from the assistant
    def on_message(self, message: dict[str, Any]) -> None:
        if message["conversation_id"] == self.assistant.conversation_id:
            replaces = self.live is not None and message["role"] != "user"
            bubble = self._add(message)
            self._show()
            if not replaces:  # a reply was already on screen while it was being written
                appear(bubble, self.assistant.config)

    def on_reply_start(self, conversation_id: str) -> None:
        if conversation_id == self.assistant.conversation_id:
            self.live = live = Bubble("assistant", "")
            self.log.add(live)
            self._show()
            appear(live, self.assistant.config)
            QTimer.singleShot(5000, lambda: self.live is live and not live.text and live.label.setText(
                "Loading the model. The first reply after a break can take a minute or more…"))

    def on_reply_delta(self, text: str) -> None:
        if self.live:
            self.live.set_text(self.live.text + text)

    def on_reply_reset(self) -> None:
        if self.live:
            self.live.set_text("")

    def on_reply_done(self) -> None:  # the saved message replaces the live one
        if self.live:
            self.live.hide()
            self.live.deleteLater()
            self.live = None
            self._show()

    def set_voice_state(self, state: str) -> None:
        self.voicebar.setVisible(state != "idle")
        self.meter.setVisible(state == "listening")
        self.meter.clear()
        key = talk_key(self.assistant.config)[0]
        self.voice_text.setText({"listening": f"Listening. Release {key} when you're done.",
                                 "transcribing": "Working out what you said…"}.get(state, ""))

    def set_level(self, level: float) -> None:
        self.meter.show_level(level)


# Tasks
class TaskDialog(QDialog):
    def __init__(self, parent: QWidget, task: dict[str, Any]):
        super().__init__(parent)
        self.setWindowTitle("Edit task")
        self.setMinimumWidth(440)
        self.title = QLineEdit(task["title"])
        self.due = QLineEdit(friendly(task["due"]) if task["due"] else "")
        self.due.setPlaceholderText("For example: friday 5pm. Leave empty for no date.")
        self.original, self.due_text, self.result_due = task["due"], self.due.text(), task["due"]
        self.notes = QPlainTextEdit(task["notes"])
        self.problem = label("", "overdue", wrap=True)
        self.problem.hide()
        form = QFormLayout()
        form.addRow("Title", self.title)
        form.addRow("Due", self.due)
        form.addRow("Notes", self.notes)
        source = f"Added from: {task['source']}"
        if task["source_time"]:
            source += f", {parse_iso(task['source_time']).astimezone():%d %b %Y %H:%M}"
        if task["source_ref"]:
            source += f"\n{task['source_ref']}"
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        box = QVBoxLayout(self)
        box.addLayout(form)
        box.addWidget(label(source, "dim", wrap=True))
        box.addWidget(self.problem)
        box.addWidget(buttons)

    def _save(self) -> None:
        text, problem = self.due.text().strip(), ""
        if not self.title.text().strip():
            problem = "A task needs a title."
        elif not text:
            self.result_due = None
        elif text != self.due_text:
            found = parse_when(text)
            if found is None or found.rest:
                problem = "I can't read that date. Try “friday 5pm” or “3 January”."
            else:
                self.result_due = found.due
        self.problem.setText(problem)
        self.problem.setVisible(bool(problem))
        if not problem:
            self.accept()


class TaskRow(QFrame):
    def __init__(self, page: "TaskListPage", task: dict[str, Any]):
        super().__init__(objectName="row")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 11, 8, 11)
        check = QCheckBox(checked=task["status"] == "done")
        check.setAccessibleName(f"Done: {task['title']}")
        check.toggled.connect(lambda on: page.set_done(task, on, self))
        text = QVBoxLayout()
        text.setSpacing(1)
        title = label(task["title"], wrap=True)
        text.addWidget(title)
        if task["due"] and task["status"] == "open":
            late = is_overdue(task["due"])
            text.addWidget(label(("Was due " if late else "Due ") + friendly(task["due"]), "overdue" if late else "dim"))
        elif task["completed_at"]:
            text.addWidget(label(f"Completed {friendly(task['completed_at'])}", "dim"))
        row.addWidget(check)
        row.addSpacing(6)
        row.addLayout(text, 1)
        row.addWidget(button("Edit", lambda: page.edit(task), "quiet"))
        row.addWidget(button("Delete", lambda: page.delete("task", task, task["title"]), "quiet"))


class ReminderRow(QFrame):
    def __init__(self, page: "TaskListPage", reminder: dict[str, Any]):
        super().__init__(objectName="row")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 11, 8, 11)
        text = QVBoxLayout()
        text.setSpacing(1)
        text.addWidget(label(reminder["text"], wrap=True))
        due = friendly(reminder["due_at"])
        repeat = {"daily": ", every day", "weekdays": ", on weekdays",
                  "weekly": f", every {due_day(reminder['due_at']):%A}"}.get(reminder["repeat"], "")
        text.addWidget(label(due[:1].upper() + due[1:] + repeat, "dim"))
        row.addLayout(text, 1)
        row.addWidget(button("Delete", lambda: page.delete("reminder", reminder, reminder["text"]), "quiet"))


class TaskListPage(Page):
    """Shared behaviour for Today and Tasks. The user's own edits work even while stopped."""

    def __init__(self, assistant: Assistant):
        super().__init__(assistant)
        self.list = ScrollList(6)
        self.undo_bar = QFrame(objectName="notice")
        row = QHBoxLayout(self.undo_bar)
        row.setContentsMargins(8, 2, 2, 2)
        self.undo_text = label("")
        row.addWidget(self.undo_text, 1)
        row.addWidget(button("Undo", self._undo))
        self.undo_bar.hide()
        self._undo_target: tuple[str, str, str] | None = None
        self._undo_timer = QTimer(self, singleShot=True, interval=12_000)
        self._undo_timer.timeout.connect(self.undo_bar.hide)

    def heading(self, text: str) -> None:
        widget = label(text, "section")
        widget.setContentsMargins(0, 16, 0, 4)
        self.list.add(widget)

    def fill(self, heading: str, rows: list[dict[str, Any]], kind: type) -> None:
        if rows:
            self.heading(heading)
            for row in rows:
                self.list.add(kind(self, row))

    def set_done(self, task: dict[str, Any], done: bool, row: QWidget) -> None:
        self.store.set_task_done(task["id"], done)
        self.store.log("action", f"You marked a task {'done' if done else 'open'}: {task['title']}")
        fold(row, self.assistant.config, lambda: self.assistant.emit("changed", {}))

    def edit(self, task: dict[str, Any]) -> None:
        dialog = TaskDialog(self, task)
        if dialog.exec():
            self.store.update("task", task["id"], title=dialog.title.text().strip(),
                              due=dialog.result_due, notes=dialog.notes.toPlainText())
            self.store.log("action", f"You edited a task: {dialog.title.text().strip()}")
            self.assistant.emit("changed", {})

    def delete(self, entity: str, row: dict[str, Any], name: str) -> None:
        self.store.delete(entity, row["id"])
        self.store.log("action", f"You deleted a {entity}: {name}")
        self._undo_target = (entity, row["id"], name)
        self.undo_text.setText(f"Deleted “{name[:60]}”")
        self.undo_bar.show()
        self._undo_timer.start()
        QTimer.singleShot(0, lambda: self.assistant.emit("changed", {}))

    def _undo(self) -> None:
        entity, id, name = self._undo_target
        self.store.restore(entity, id)
        self.store.log("action", f"You restored a {entity}: {name}")
        self.undo_bar.hide()
        self.assistant.emit("changed", {})


class TodayPage(TaskListPage):
    def __init__(self, assistant: Assistant):
        super().__init__(assistant)
        self.title = label("Today", "title")
        self.date = label("", "dim", wrap=True)
        self.box.addWidget(self.title)
        self.box.addWidget(self.date)
        self.approvals = Approvals(assistant, lambda: assistant.emit("changed", {}))
        self.box.addWidget(self.approvals)
        self.box.addWidget(self.list, 1)
        self.box.addWidget(self.undo_bar)

    def refresh(self) -> None:
        now = datetime.now()
        self.date.setText(f"{now:%A}, {now.day} {now:%B %Y}")
        self.approvals.refresh()
        view = today_view(self.store)
        self.list.clear()
        events = self.assistant.school.events(now.date(), now.date())
        counts = [(len(view["overdue"]), "overdue"), (len(view["today"]), "due today"), (len(view["upcoming"]), "coming up")]
        if said := ", ".join(f"{n} {what}" for n, what in counts if n):
            self.date.setText(f"{self.date.text()}. You have {said}.")
        if events:
            self.list.add(label("In your calendar", "section"))
            for event in events:
                self.list.add(label(describe_event(event), wrap=True))
        self.fill("Overdue", view["overdue"], TaskRow)
        self.fill("Due today", view["today"], TaskRow)
        self.fill("Reminders today", view["reminders"], ReminderRow)
        self.fill("Next 7 days", view["upcoming"], TaskRow)
        if not any(view.values()) and not events:
            undated = len(self.store.tasks())
            extra = f" You have {undated} open task{'s' if undated != 1 else ''} without a date this week." if undated else ""
            self.list.add(label("Nothing is due today or in the next 7 days." + extra, "dim", wrap=True))


class TasksPage(TaskListPage):
    def __init__(self, assistant: Assistant):
        super().__init__(assistant)
        self.show_done = False
        top = QHBoxLayout()
        top.addWidget(label("Tasks", "title"))
        top.addStretch()
        self.open_button = button("Open", lambda: self._show(False), "seg")
        self.done_button = button("Done", lambda: self._show(True), "seg")
        for b in (self.open_button, self.done_button):
            b.setCheckable(True)
            top.addWidget(b)
        self.box.addLayout(top)
        self.input = QLineEdit(placeholderText="Lab report by Friday 5pm")
        self.input.setAccessibleName("New task or reminder")
        self.input.returnPressed.connect(lambda: self._add(_task))
        add = QHBoxLayout()
        add.addWidget(self.input, 1)
        add.addWidget(button("Add task", lambda: self._add(_task), "primary"))
        add.addWidget(button("Add reminder", lambda: self._add(_reminder)))
        self.box.addLayout(add)
        self.problem = label("", "overdue", wrap=True)
        self.problem.hide()
        self.input.textEdited.connect(self.problem.hide)
        self.box.addWidget(self.problem)
        self.box.addWidget(self.list, 1)
        self.box.addWidget(self.undo_bar)

    def _show(self, done: bool) -> None:
        self.show_done = done
        self.refresh()

    def _add(self, parse: Callable) -> None:
        text = self.input.text().strip()
        if not text:
            self.input.setFocus()
            return
        route = parse(text)
        ok, message = (False, route.reply) if route.reply else \
            self.assistant.actions.run(route.tool, route.args, None, "manual")
        self.problem.setText("" if ok else message)
        self.problem.setVisible(not ok)
        if ok:
            self.input.clear()
            self.show_done = False
            self.assistant.emit("changed", {})

    def refresh(self) -> None:
        self.open_button.setChecked(not self.show_done)
        self.done_button.setChecked(self.show_done)
        self.list.clear()
        if self.show_done:
            tasks = self.store.tasks("done")[:200]
            for task in tasks:
                self.list.add(TaskRow(self, task))
            if not tasks:
                self.list.add(label("No completed tasks yet.", "dim"))
            return
        tasks, reminders = self.store.tasks(), self.store.reminders()
        for task in tasks:
            self.list.add(TaskRow(self, task))
        if not tasks:
            self.list.add(label("No open tasks. Add one above, or tell Molly in Chat.", "dim"))
        self.fill("Reminders", reminders, ReminderRow)


# Activity
class MemoryRow(QFrame):
    def __init__(self, page: "MemoryPage", memory: dict[str, Any]):
        super().__init__(objectName="row")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 11, 8, 11)
        text = QVBoxLayout()
        text.setSpacing(1)
        text.addWidget(label(memory["text"], wrap=True))
        text.addWidget(label(f"Saved {friendly(memory['created_at'])}", "dim"))
        row.addLayout(text, 1)
        row.addWidget(button("Edit", lambda: page.edit(memory), "quiet"))
        row.addWidget(button("Forget", lambda: page.delete("memory", memory, memory["text"]), "quiet"))


class MemoryPage(TaskListPage):
    def __init__(self, assistant: Assistant):
        super().__init__(assistant)
        self.search = QLineEdit(placeholderText="Search memory", clearButtonEnabled=True)
        self.search.setFixedWidth(260)
        self.search.textChanged.connect(lambda: self.refresh())
        top = QHBoxLayout()
        top.addWidget(label("Memory", "title"))
        top.addStretch()
        top.addWidget(self.search)
        self.box.addLayout(top)
        self.box.addWidget(label("Facts you've asked Molly to remember. She uses them in her replies, and nothing is saved unless you ask.", "dim", wrap=True))
        self.input = QLineEdit(placeholderText="My studio group meets on Tuesdays")
        self.input.setAccessibleName("New memory")
        self.input.returnPressed.connect(self._add)
        add = QHBoxLayout()
        add.addWidget(self.input, 1)
        add.addWidget(button("Remember", self._add, "primary"))
        self.box.addLayout(add)
        self.box.addWidget(self.list, 1)
        self.box.addWidget(self.undo_bar)

    def _add(self) -> None:
        if text := self.input.text().strip():
            self.assistant.actions.run("remember", {"fact": text}, None, "manual")
            self.input.clear()
            self.assistant.emit("changed", {})
        self.input.setFocus()

    def edit(self, memory: dict[str, Any]) -> None:
        text, ok = QInputDialog.getMultiLineText(self, "Edit memory", "What Molly should remember", memory["text"])
        if ok and text.strip():
            self.store.update("memory", memory["id"], text=text.strip())
            self.store.log("action", f"You edited a memory: {text.strip()}")
            self.assistant.emit("changed", {})

    def refresh(self) -> None:
        words = self.search.text().lower().split()
        self.list.clear()
        rows = [m for m in reversed(self.store.memories()) if all(w in m["text"].lower() for w in words)]
        for memory in rows:
            self.list.add(MemoryRow(self, memory))
        if not rows:
            self.list.add(label("Nothing matches." if words else "Nothing saved yet. Add something above, or tell Molly “remember that…”.", "dim", wrap=True))


class ActivityPage(Page):
    def __init__(self, assistant: Assistant):
        super().__init__(assistant)
        self.filter = QLineEdit(placeholderText="Filter activity", clearButtonEnabled=True)
        self.filter.setFixedWidth(260)
        self.filter.textChanged.connect(lambda: self.refresh())
        top = QHBoxLayout()
        top.addWidget(label("Activity", "title"))
        top.addStretch()
        top.addWidget(self.filter)
        self.box.addLayout(top)
        self.box.addWidget(label("Everything Molly has done, newest first. Hover over a row for details.", "dim"))
        self.tree = QTreeWidget(rootIsDecorated=False, alternatingRowColors=True, uniformRowHeights=True)
        self.tree.setHeaderLabels(["Time", "What happened", "Result"])
        self.tree.setColumnWidth(0, 150)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(1, self.tree.header().ResizeMode.Stretch)
        self.tree.setColumnWidth(2, 100)
        self.box.addWidget(self.tree, 1)

    def refresh(self) -> None:
        words = self.filter.text().lower().split()
        danger = QColor(theme.colors(QApplication.instance())["danger"])
        self.tree.clear()
        for row in self.store.activities(500):
            if not all(w in f"{row['summary']} {row['detail']} {row['kind']}".lower() for w in words):
                continue
            when = parse_iso(row["created_at"]).astimezone()
            result = {"ok": "Done", "error": "Failed", "stopped": "Stopped", "blocked": "Needs approval"}[row["status"]]
            item = QTreeWidgetItem([f"{when:%d %b, %H:%M:%S}", " ".join(row["summary"].split()), result])
            for column in range(3):
                item.setToolTip(column, f"{row['summary']}\n{row['detail']}".strip())
            if row["status"] != "ok":
                item.setForeground(2, danger)
            self.tree.addTopLevelItem(item)
