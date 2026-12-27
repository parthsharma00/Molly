"""Requests waiting for the user's yes or no. Used on the Business and Today pages."""
from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..assistant import Assistant
from ..when import friendly


class Approvals(QWidget):
    """Hidden when nothing is waiting, except to show how the last decision turned out until the page is left."""
    decided = Signal(bool, str)

    def __init__(self, assistant: Assistant, done: Callable[[], None]):
        super().__init__()
        self.assistant, self.done = assistant, done
        self._busy = False
        self._shown: list[str] | None = None
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(2)
        self.box.addWidget(self._label("Waiting for your approval", "section"))
        self.rows = QVBoxLayout()
        self.box.addLayout(self.rows)
        self.outcome = self._label("")
        self.box.addWidget(self.outcome)
        self.outcome.hide()
        self.decided.connect(self._decided)
        self.refresh()

    def _label(self, text: str, name: str = "") -> QLabel:
        label = QLabel(text, objectName=name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    def refresh(self) -> None:
        if self._busy:
            return
        waiting = self.assistant.actions.pending()
        if [a["id"] for a in waiting] != self._shown:
            self._shown = [a["id"] for a in waiting]
            while self.rows.count():
                row = self.rows.takeAt(0).widget()
                row.hide()
                row.deleteLater()
            for a in waiting:
                self.rows.addWidget(self._row(a))
        self.box.itemAt(0).widget().setVisible(bool(waiting))
        self.setVisible(bool(waiting) or bool(self.outcome.text()))

    def _row(self, a: dict) -> QFrame:
        row = QFrame(objectName="row")
        line, text = QHBoxLayout(row), QVBoxLayout()
        line.setContentsMargins(14, 11, 8, 11)
        text.addWidget(self._label(a["summary"]))
        text.addWidget(self._label(f"Asked {friendly(a['created_at'])}. Expires {friendly(a['expires_at'])}.", "dim"))
        line.addLayout(text, 1)
        for name, approve, style in (("Approve", True, "primary"), ("Decline", False, "")):
            b = QPushButton(name, objectName=style)
            b.setAccessibleName(f"{name}: {a['summary']}")
            b.clicked.connect(lambda _=False, approve=approve: self.decide(a["id"], approve))
            line.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
        return row

    def decide(self, id: str, approve: bool) -> None:
        """Approving may talk to an outside service, so it runs in the background."""
        if self._busy:
            return
        self._busy = True
        for b in self.findChildren(QPushButton):
            b.setEnabled(False)
        self._say("Making the change…" if approve else "One moment…")

        def work() -> None:
            try:
                result = self.assistant.actions.decide(id, approve)
            except Exception as exc:  # a stop, or the database closing
                result = False, f"That didn't finish: {exc or 'stopped'}. Check whether anything changed before asking again."
            try:
                self.decided.emit(*map(lambda v: v if isinstance(v, bool) else str(v), result))
            except RuntimeError:
                pass  # the window has closed
        threading.Thread(target=work, name="approval", daemon=True).start()

    def _decided(self, ok: bool, message: str) -> None:
        self._busy, self._shown = False, None
        self._say(message, "" if ok else "overdue")
        self.refresh()
        self.done()

    def _say(self, text: str, style: str = "") -> None:
        self.outcome.setText(text)
        self.outcome.setObjectName(style)
        self.outcome.style().unpolish(self.outcome)
        self.outcome.style().polish(self.outcome)
        self.outcome.setVisible(bool(text))

    def hideEvent(self, event) -> None:
        if not self._busy and not event.spontaneous():
            self._say("")
        super().hideEvent(event)
