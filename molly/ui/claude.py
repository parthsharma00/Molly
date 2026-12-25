"""The Claude page: sessions on this computer, and the work Molly has given to Claude Code."""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget)

from ..assistant import Assistant
from ..claude_code import describe_run, name_of
from ..when import friendly
from .connect import Row
from .pages import Page, ScrollList, button, label

LIVE = {"busy": "working now", "idle": "open, waiting for you", "waiting": "open, waiting for you"}


class ClaudePage(Page):
    looked = Signal()  # sessions were read again, on another thread
    switched = Signal(bool, str)

    def __init__(self, assistant: Assistant):
        super().__init__(assistant)
        self.claude, self.config = assistant.claude, assistant.config
        self.search = QLineEdit(placeholderText="Search your sessions", clearButtonEnabled=True)
        self.search.setFixedWidth(260)
        top = QHBoxLayout()
        top.addWidget(label("Claude Code", "title"))
        top.addStretch()
        top.addWidget(self.search)
        self.box.addLayout(top)
        self.read = QCheckBox("List and search my Claude Code sessions on this computer")
        self.read.clicked.connect(lambda on: self._switch("connect_claude_code" if on else "disconnect_claude_code"))
        self.work = QCheckBox("Start sessions for me, within my Claude plan's limits. Paid usage is never used")
        self.work.clicked.connect(self._switch_work)
        self.box.addWidget(self.read)
        self.box.addWidget(self.work)
        self.note = label("", "dim", wrap=True)
        self.box.addWidget(self.note)
        self.list = ScrollList()
        self.box.addWidget(self.list, 1)
        self._wait = QTimer(self, singleShot=True, interval=250)
        self._wait.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self._wait.start())
        self._poll = QTimer(self, interval=6000)
        self._poll.timeout.connect(self._look)
        self._looking = False
        self.looked.connect(self._looked)
        self.switched.connect(self._switched)

    # On and off
    def _switch(self, tool: str) -> None:
        """Checking the sign-in takes a moment, so it runs in the background."""
        self.read.setEnabled(False)
        self.work.setEnabled(False)
        self.note.setText("One moment…")
        threading.Thread(target=lambda: self.switched.emit(*self.assistant.actions.run(tool, {}, None, "manual")), daemon=True).start()

    def _switch_work(self, on: bool) -> None:
        if on:
            self._switch("connect_claude_work")
        else:
            self.config.claude_work = False
            self.config.save()
            self.refresh()

    def _switched(self, ok: bool, message: str) -> None:
        self.read.setEnabled(True)
        self.work.setEnabled(True)
        self.refresh()
        if not ok:
            self.note.setText(message)
        self._look()

    # Contents
    def showEvent(self, event) -> None:
        self._poll.start()
        self._look()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._poll.stop()
        super().hideEvent(event)

    def _look(self) -> None:
        if self._looking or not self.config.claude_history:
            return
        self._looking = True

        def work() -> None:
            try:
                self.claude.history.refresh(newest=20)
                self.claude.live()
            finally:
                self.looked.emit()
        threading.Thread(target=work, name="claude-page", daemon=True).start()

    def _looked(self) -> None:
        self._looking = False
        if self.isVisible():
            self.refresh()

    def refresh(self) -> None:
        on = self.config.claude_history
        self.read.setChecked(on)
        self.work.setChecked(self.config.claude_work)
        self.search.setVisible(on)
        place = self.list.verticalScrollBar().value()
        self.list.clear()
        runs = self.claude.runner.runs(12)
        if runs:
            self._heading("Work I've given to Claude")
            for run in runs:
                self.list.add(self._run(run))
        if not on:
            self.note.setText("Off. Molly only reads what Claude Code has already stored on this computer. Turning it off deletes her index, "
                              "never the sessions.")
            return
        words, live = self.search.text().strip(), self.claude._live[1]
        rows = self.claude.history.search(words, 20) if words else self.claude.history.recent(30)
        total = self.claude.history.count()
        self.note.setText(f"{total} session{'s' if total != 1 else ''} on this computer, {len(live)} open now. To start one, ask in Chat: "
                          "“ask Claude Code to build a landing page”." if not words else f"{len(rows)} matching")
        self._heading("Your sessions" if not words else "Matching sessions")
        for s in rows:
            state = live.get(s["id"])
            when = LIVE.get(str(state.get("status")), "open now") if state else friendly(s["last_at"]) if s["last_at"] else "date unknown"
            text = f"“{s['found']}”" if words else s["last_text"][:220]
            self.list.add(Row(name_of(s), [(f"{s['project'] or 'Unknown folder'}, {when}", "dim"), (text, "dim")], [
                button("Copy resume command", lambda id=s["id"]: QApplication.clipboard().setText(f"claude --resume {id}"), "quiet")]))
        if not rows:
            self.list.add(label("Nothing matches." if words else "No sessions with messages were found.", "dim"))
        QTimer.singleShot(0, lambda: self.list.verticalScrollBar().setValue(place))

    def _heading(self, text: str) -> None:
        widget = label(text, "section")
        widget.setContentsMargins(0, 14, 0, 4)
        self.list.add(widget)

    def _run(self, run: dict[str, Any]) -> Row:
        title = run["objective"].splitlines()[0][:160]
        if run["kind"] == "review":
            title = "Review by a second session"
        elif run["kind"] == "follow_up":
            title = f"Follow-up: {title}"
        words = {"queued": "Waiting for its turn", "running": "Working", "done": "Finished", "failed": "Failed", "stopped": "Stopped",
                 "limited": "On hold, plan limit reached"}[run["status"]]
        actions: list[QWidget] = []
        if run["status"] in ("queued", "running"):
            actions.append(button("Stop", lambda: self._stop(run["id"])))
        else:
            actions.append(button("Show result", lambda: self._show(title, describe_run(run)), "quiet"))
        if Path(run["folder"]).is_dir():
            actions.append(button("Open folder", lambda: os.startfile(run["folder"]), "quiet"))
        latest = run["progress"] if run["status"] == "running" else run["result"]
        return Row(title, [(f"{words}, {friendly(run['finished_at'] or run['created_at'])}", "overdue" if run["status"] in ("failed", "limited") else "dim"),
                           (" ".join(latest.split())[:260], "dim")], actions)

    def _stop(self, id: str) -> None:
        self.assistant.actions.run("stop_claude_work", {"which": id}, None, "manual")
        QTimer.singleShot(0, self.refresh)

    def _show(self, title: str, text: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title[:80])
        dialog.resize(640, 460)
        view = QPlainTextEdit(text, readOnly=True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        box = QVBoxLayout(dialog)
        box.addWidget(view, 1)
        box.addWidget(buttons)
        dialog.exec()
