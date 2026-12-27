"""The Personality page: who the real Molly is, her permission, the style learned from her messages, and her voice."""
from __future__ import annotations

import threading
from typing import Any

import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLineEdit, QMessageBox,
    QPlainTextEdit, QVBoxLayout, QWidget)

from .. import reference
from ..assistant import Assistant
from ..persona import FIELDS, MAX_WORDS, MODES, NotPermitted, TooLittle
from ..voice import clone
from ..voice.audio import read_file
from ..voice.tts import Speaker
from ..whatsapp import NOTE_LIMIT_S, SOURCES, WhatsApp, log_failure
from ..when import friendly
from .connect import Row, WorkPage, _who
from .pages import ScrollList, button, label

STYLES = {"casual": "Casual chat", "work": "Professional work", "motivation": "Motivation"}
PLAY_RATE = 24_000


def learn(app: WhatsApp, persona) -> bool:
    """Learn her style in the background, with the usual progress and Stop button."""
    def work(token) -> tuple[str, str]:
        try:
            profile = persona.learn(token, app.progress)
        except (TooLittle, NotPermitted) as exc:
            return "error", str(exc)
        return "learned", f"Learned from {profile['basis']['messages']:,} of her messages. Anything you had changed was kept."
    return app.run(work)


class ClipDialog(QDialog):
    """Trim one voice note and correct its words, before it becomes the voice reference."""

    def __init__(self, page: "PersonalityPage", note: dict[str, Any]):
        super().__init__(page)
        self.page, self.note = page, note
        self.setWindowTitle("Use this voice note")
        self.setMinimumWidth(520)
        seconds = note["clip"]["seconds"]
        self.start, self.end = QDoubleSpinBox(), QDoubleSpinBox()
        for box, value in ((self.start, 0), (self.end, min(seconds, 15))):
            box.setRange(0, seconds)
            box.setDecimals(1)
            box.setSingleStep(0.2)
            box.setSuffix(" s")
            box.setValue(value)
        self.words = QPlainTextEdit(note["transcript"])
        self.words.setAccessibleName("Exact words in this part")
        self.problem = label("", "overdue", wrap=True)
        self.problem.hide()
        form = QFormLayout()
        form.addRow("Start", self.start)
        form.addRow("End", self.end)
        form.addRow("Words", self.words)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Use this clip", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        box = QVBoxLayout(self)
        box.addWidget(label("The clip must contain only her voice: no one else, no music and no TV. 8 to 20 seconds works best. Write exactly "
                            "what she says between the start and the end, because the words affect how the voice sounds.", wrap=True))
        box.addLayout(form)
        box.addWidget(button("Play this part", lambda: page._play(note, self.start.value(), self.end.value())))
        box.addWidget(self.problem)
        box.addWidget(buttons)

    def _save(self) -> None:
        try:
            reference.use(self.page.persona, self.page.app.folder, self.note["id"], self.start.value(), self.end.value(), self.words.toPlainText())
        except (clone.RecordingError, NotPermitted) as exc:
            self.problem.setText(str(exc))
            self.problem.show()
            return
        self.page.speaker.clone.close()  # it loaded the previous recording
        self.accept()

    def done(self, result: int) -> None:
        self.page.speaker.cancel()
        super().done(result)


class PersonalityPage(WorkPage):
    VIEWS = ("Who is Molly", "Voice notes", "Style", "Voice")

    def __init__(self, assistant: Assistant, app: WhatsApp, speaker: Speaker):
        super().__init__(assistant, app)
        self.persona, self.speaker = assistant.persona, speaker
        self.view, self.style, self._decided = 0, "casual", ""
        self.box.addWidget(label("Personality", "title"))
        self.box.addWidget(label("Molly can write the way the person she is named after writes. It is learned on this computer from chats you "
                                 "import. She stays an AI assistant, and never repeats or mentions those chats.", "dim", wrap=True))
        self._add_progress()
        self.tabs, tabs = [], QHBoxLayout()
        for i in range(len(self.VIEWS)):
            b = button("", lambda i=i: self.show_view(i), "seg")
            b.setCheckable(True)
            self.tabs.append(b)
            tabs.addWidget(b)
        tabs.addStretch()
        self.box.addLayout(tabs)
        self.list = ScrollList()
        self.box.addWidget(self.list, 1)
        self._show_busy(False)

    def show_view(self, index: int) -> None:
        self.view = index
        self.refresh()

    def _later(self) -> None:
        """Refresh once the click that asked for it is over, because refreshing deletes the widget that was clicked."""
        QTimer.singleShot(0, self.refresh)

    def refresh(self) -> None:
        if any(e.isModified() and e.hasFocus() for e in self.list.findChildren(QLineEdit)):
            return  # don't throw away what is being typed
        unsure = len(self.persona.notes(certain=False))
        for i, b in enumerate(self.tabs):
            b.setText(self.VIEWS[i] + (f" ({unsure})" if i == 1 and unsure else ""))
            b.setChecked(i == self.view)
        place = self.list.verticalScrollBar().value()
        self.list.clear()
        self._views()[self.view]()
        QTimer.singleShot(0, lambda: self.list.verticalScrollBar().setValue(place))

    def _views(self) -> tuple:
        return self._people, self._voice_notes, self._style, self._voice

    def _text(self, text: str, style: str = "dim") -> None:
        self.list.add(label(text, style, wrap=True))

    def _heading(self, text: str) -> None:
        widget = label(text, "section")
        widget.setContentsMargins(0, 16, 0, 4)
        self.list.add(widget)

    def _bar(self, *widgets: QWidget) -> None:
        bar = QWidget()
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 6, 0, 6)
        for w in widgets:
            row.addWidget(w)
        row.addStretch()
        self.list.add(bar)

    def _allowed(self) -> bool:
        if not self.persona.permission:
            self._text("This is off until you confirm, under Who is Molly, that she has agreed.")
        return bool(self.persona.permission)

    # Who is Molly
    def _people(self) -> None:
        when = self.persona.permission
        self.agreed = QCheckBox("She has agreed that her messages and voice notes can be used this way", checked=bool(when))
        self.agreed.clicked.connect(self._permit)
        self.list.add(self.agreed)
        self._text(f"You confirmed this {friendly(when)}. Untick it to stop using her style and voice." if when else
                   "Nothing is learned and no voice is used until you confirm this.")
        self._heading("Which person is she?")
        chats = self.persona.chats()
        for chat in chats:
            pick = QComboBox()
            pick.setAccessibleName(f"Who is Molly in {chat['name']}")
            pick.addItem("Not in this chat", "")
            for p in chat["people"]:
                pick.addItem(f"{p['name']} ({p['messages']:,})", p["name"])
            pick.setCurrentIndex(max(0, pick.findData(chat["molly"])))
            pick.activated.connect(lambda _, id=chat["id"], pick=pick: (self.persona.choose(id, pick.currentData()), self._later()))
            total = sum(p["messages"] for p in chat["people"])
            self.list.add(Row(chat["name"], [(f"{SOURCES[chat['source']]}, {total:,} messages", "dim")], [pick]))
        self._text("Only messages and voice notes from the person you pick are used." if chats else "Import a chat on the Imported chats page first.")

    def _permit(self, on: bool) -> None:
        self.persona.permit(on)
        config = self.assistant.config
        if not on and reference.in_use() and config.voice == "custom":
            config.voice = config.fallback_voice
            config.save()
            self.speaker.clone.close()
        self._say("" if on else "Her style and voice are no longer used. What was learned stays until you delete it under Style and Voice.")
        self._later()

    # The voice reference
    def _voice(self) -> None:
        if reference.in_use():  # can always be deleted, even after permission is withdrawn
            self.list.add(Row(f"Voice reference: {clone.saved_voice()['source']}", [
                ("To hear it, choose Custom voice in Settings > Voice.", "dim")], [button("Delete this voice", self._delete_voice)]))
        if not self._allowed():
            return
        self._text("Choose one voice note to copy her voice from. It must contain only her voice, and recordings are never joined. The best "
                   "are 8 to 20 seconds, clear and quiet in the background. Listen first, because Molly can't tell who is speaking.")
        new = len(reference.unjudged(self.persona))
        if new and not self.app.busy:
            self._bar(button(f"Check her voice notes ({new})", self._judge, "primary"))
        rows = reference.candidates(self.persona)
        for r in rows[:100]:
            seconds = r["clip"]["seconds"]
            quality = f"{seconds:.0f} seconds. {', '.join(r['clip']['problems']).capitalize() or 'Clear, with a good level'}"
            self.list.add(Row(r["transcript"] or "Not transcribed yet", [(_who(r), "dim"), (quality, "dim")], [
                button("Play", lambda r=r: self._play(r), "quiet"), button("Use…", lambda r=r: self._use(r)),
                button("Not her", lambda id=r["id"]: self._decide(id, "other"), "quiet")]))
        if self._decided:
            self._bar(button("Undo last choice", lambda: self._decide(self._decided, ""), "quiet"))
        if not rows and not new:
            self._text("No voice notes that are certainly hers are long and clear enough.")

    def _judge(self) -> None:
        self._begin(self.app.run(lambda token: reference.judge_all(self.persona, self.app.folder, token, self.app.progress)))

    def _use(self, note: dict[str, Any]) -> None:
        saved = clone.saved_voice()
        if saved and QMessageBox.question(self, "Replace the voice", f"Molly already has a voice reference ({saved['source']}). Replace it?") \
                != QMessageBox.StandardButton.Yes:
            return
        if ClipDialog(self, note).exec():
            self._say("Saved as the voice reference. Choose Custom voice in Settings > Voice to use it.")
        self._later()

    def _delete_voice(self) -> None:
        if QMessageBox.question(self, "Delete this voice", "Delete Molly's copy of this clip? The voice note itself stays in Chats.") \
                != QMessageBox.StandardButton.Yes:
            return
        self.speaker.clone.close()
        clone.remove_voice()
        config = self.assistant.config
        if config.voice == "custom":
            config.voice = config.fallback_voice
            config.save()
        self._later()

    # Voice notes to decide about
    def _voice_notes(self) -> None:
        if not self._allowed():
            return
        waiting = self.persona.to_transcribe()
        buttons = [button(f"Transcribe her voice notes ({len(waiting)})", lambda: self._begin(self.app.start_transcribing(only=waiting)))] \
            if waiting and not self.app.busy else []
        if self._decided:
            buttons.append(button("Undo last choice", lambda: self._decide(self._decided, ""), "quiet"))
        self._bar(*buttons)
        rows = self.persona.notes(certain=False)
        self._text("These may be hers, but the export doesn't say so for certain. Listen, then choose. Undecided ones are never used."
                   if rows else "No voice notes need a decision.")
        for r in rows:
            why = r["note"] or "An audio file rather than a voice note, so someone else may be speaking."
            self.list.add(Row(r["transcript"] or "Not transcribed yet", [(_who(r), "dim"), (why, "overdue")], [
                button("Play", lambda r=r: self._play(r), "quiet"), button("Molly", lambda id=r["id"]: self._decide(id, "molly")),
                button("Someone else", lambda id=r["id"]: self._decide(id, "other"))]))

    def _decide(self, id: str, speaker: str) -> None:
        self.persona.decide(id, speaker)
        self._decided = id if speaker else ""
        self._later()

    def _play(self, note: dict[str, Any], start: float = 0, end: float = NOTE_LIMIT_S) -> None:
        """Play a voice note, or part of one, through Molly. Playing another one stops it."""
        self.speaker.cancel()

        def work() -> None:
            try:
                sound = read_file(str(self.app.folder / note["path"]), PLAY_RATE, end)[int(start * PLAY_RATE):]
                self.speaker.play((np.clip(sound, -1, 1) * 32767).astype(np.int16), PLAY_RATE)
            except Exception as exc:
                log_failure("Could not play a voice note", exc)
                self.assistant.emit("notice", {"text": "That voice note couldn't be played. The file may be damaged."})
        threading.Thread(target=work, name="play-note", daemon=True).start()

    # The style
    def _style(self) -> None:
        if not self._allowed():
            return
        profile = self.persona.profile
        ready = any(c["molly"] for c in self.persona.chats())
        go = button("Learn again" if profile else "Learn her style", lambda: self._begin(learn(self.app, self.persona)), "" if profile else "primary")
        go.setEnabled(ready and not self.app.busy)
        if not profile:
            self._bar(go)
            self._text("Molly counts habits such as message length, punctuation, emoji and greetings. She keeps the numbers, not the messages."
                       if ready else "First pick which person she is, under Who is Molly.")
            return
        use = QCheckBox("Use this style in Molly's replies", checked=bool(profile["active"]))
        use.clicked.connect(lambda on: (self.persona.set_active(on), self._later()))
        self._bar(use, go, button("Delete what was learned…", self._delete, "quiet"))
        basis = profile["basis"]
        self._text(f"Learned {friendly(profile['built_at'])} from {basis['messages']:,} messages and {basis['notes']} voice notes. "
                   "Learning again keeps everything you change here.")
        styles = []
        for key in MODES:
            b = button(STYLES[key], lambda key=key: self._show_style(key), "seg")
            b.setCheckable(True)
            b.setChecked(key == self.style)
            styles.append(b)
        self._bar(*styles)
        chosen = profile["styles"][self.style]
        self.fields: dict[str, QLineEdit] = {}
        for field, name in FIELDS.items():
            v = chosen["fields"][field]
            self.list.add(label(name, "dim"))
            edit = self.fields[field] = QLineEdit(v["suggested"] if v["edited"] is None else v["edited"])
            edit.setAccessibleName(name)
            edit.setCursorPosition(0)
            edit.editingFinished.connect(lambda field=field, edit=edit: self._edit(field, edit))
            self.list.add(edit)
            if v["edited"] is not None:
                self._bar(label(f"Changed by you. Suggested: {v['suggested'] or 'nothing'}", "dim", wrap=True),
                          button("Use suggestion", lambda field=field: (self.persona.edit(self.style, field, None), self._later()), "quiet"))
        self._heading("Expressions")
        self._text("Phrases she repeats. Molly only uses the ones you tick, so leave out anything private.")
        offered = {e["text"]: e["count"] for e in basis["expressions"]}
        for text in [*[e for e in chosen["expressions"] if e not in offered], *offered]:
            box = QCheckBox(f"{text}  ({offered[text]} times)".replace("&", "&&") if text in offered else text.replace("&", "&&"),
                            checked=text in chosen["expressions"])
            box.clicked.connect(lambda on, text=text: (self.persona.tick(self.style, text, on), self._later()))
            self.list.add(box)
        self.own = QLineEdit(placeholderText="Add your own expression, then press Enter")
        self.own.returnPressed.connect(self._add_own)
        self.list.add(self.own)
        self._heading("What the language model is told")
        exact = self.persona.text(self.style)
        self.preview = label(exact, "reminder", wrap=True)
        self.list.add(self.preview)
        self._text(f"{len(exact.split())} of {MAX_WORDS} words. Anything over the limit is left out."
                   + ("" if profile["active"] else " Not in use, because the style is off."))

    def _show_style(self, style: str) -> None:
        self.style = style
        self._later()

    def _edit(self, field: str, edit: QLineEdit) -> None:
        if edit.isModified():
            edit.setModified(False)
            self.persona.edit(self.style, field, edit.text())
            self._later()

    def _add_own(self) -> None:
        text = self.own.text()
        self.own.setModified(False)
        self.persona.tick(self.style, text, True)
        self._later()

    def _delete(self) -> None:
        if QMessageBox.question(self, "Delete what was learned", "Delete the learned style and everything you changed in it? Imported chats stay, "
                                "and you can learn it again.") == QMessageBox.StandardButton.Yes:
            self.persona.delete()
            self._say("Deleted. Molly is back to her ordinary style.")
            self._later()
