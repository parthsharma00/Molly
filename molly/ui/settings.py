"""Settings: General, Voice, Microphone, and Overlay."""
from __future__ import annotations

import logging
import threading
from ctypes import wintypes
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QKeySequenceEdit,
    QMessageBox, QPlainTextEdit, QTabWidget, QVBoxLayout, QWidget)

from .. import __version__, startup
from ..config import Config, models_dir
from ..llm import ModelUnavailable
from ..voice import audio, clone
from ..voice.controller import hear
from ..voice.hotkey import (
    KEY_NOTES, TALK_KEYS, WM_INPUT, KeyFinder, MakerEvents, describe_raw, read_raw_input, talk_key, watch_raw_input)
from ..voice.stt import SAMPLE_RATE, Recorder, SpeechError
from .pages import LevelMeter, button, label

log = logging.getLogger(__name__)
SAMPLE = "Hi, it's Molly. You have two things due tomorrow, and I'll remind you about both of them."
TABS = {"general": 0, "voice": 1, "microphone": 2, "overlay": 3}
TEST_S, METER_LIMIT_S = 4, 60


def _combo(options: list[tuple[str, str]], current: str) -> QComboBox:
    combo = QComboBox()
    if current not in [value for _, value in options]:
        options = [(current, current), *options]
    for text, value in options:
        combo.addItem(text, value)
    combo.setCurrentIndex(combo.findData(current))
    return combo


def _row(*widgets: QWidget) -> QHBoxLayout:
    row = QHBoxLayout()
    for widget in widgets:
        row.addWidget(widget)
    row.addStretch()
    return row


class KeyDialog(QDialog):
    """Press any key to see what Windows receives, and whether it can be held to talk."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("Find my key")
        self.setMinimumWidth(460)
        self.value = ""
        self.text = label("Press the key you want, hold it for a second, then let go.", wrap=True)
        self.text.setMinimumHeight(90)
        self.use = button("Use this key", self.accept, "primary")
        self.use.setEnabled(False)
        self.again = button("Try again", self.start)
        close = button("Close", self.reject)
        for b in (self.use, self.again, close):
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # so the key being tried presses nothing
        box = QVBoxLayout(self)
        box.addWidget(self.text)
        box.addLayout(_row(self.use, self.again, close))
        self._maker = MakerEvents()
        self._finder: KeyFinder | None = None
        self._timer = QTimer(self, interval=15)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self.value = ""
        self.use.setEnabled(False)
        self.text.setText("Press the key you want, hold it for a second, then let go.")
        self._finder = KeyFinder()
        watch_raw_input(int(self.winId()))
        self._timer.start()
        self.setFocus()

    def _tick(self) -> None:
        if event := self._maker.poll():
            self._finder.other.append(event)
        if found := self._finder.poll():
            self._stop()
            self.value = found.value
            self.text.setText(found.text)
            self.use.setEnabled(bool(found.value))

    def _stop(self) -> None:
        self._timer.stop()
        watch_raw_input(None)

    def nativeEvent(self, kind, message):
        if self._finder and self._timer.isActive():
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_INPUT:
                scan, other = describe_raw(read_raw_input(msg.lParam))
                self._finder.scan = self._finder.scan or scan
                if other:
                    self._finder.other.append(other)
        return False, 0

    def keyPressEvent(self, event) -> None:
        event.accept()  # Escape and Enter are being tried, not used

    def done(self, result: int) -> None:
        self._stop()
        super().done(result)


class SettingsDialog(QDialog):
    """Tests and previews apply the choices straight away; Cancel puts the old ones back."""

    def __init__(self, window, tab: str = "general"):
        super().__init__(window)
        self.setWindowTitle("Settings")
        self.setMinimumSize(620, 700)
        self.window_, self.config = window, window.config
        self.voice, self.speaker = window.voice, window.speaker
        self.original = asdict(self.config)
        self._meter: Recorder | None = None
        self._waiting: np.ndarray | None = None
        self.tabs = QTabWidget()
        for name, page in (("General", self._general()), ("Voice", self._voice_tab()),
                           ("Microphone", self._microphone()), ("Overlay and shortcut", self._overlay())):
            self.tabs.addTab(page, name)
        self.tabs.currentChanged.connect(lambda _: self._stop_tests())
        self.tabs.setCurrentIndex(TABS[tab])
        self.problem = label("", "overdue", wrap=True)
        self.problem.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        for b in buttons.buttons():
            b.setAutoDefault(False)
        box = QVBoxLayout(self)
        box.addWidget(self.tabs, 1)
        box.addWidget(self.problem)
        box.addWidget(buttons)
        self._meter_limit = QTimer(self, singleShot=True, interval=METER_LIMIT_S * 1000)
        self._meter_limit.timeout.connect(self._stop_tests)
        self._test_timer = QTimer(self, singleShot=True, interval=TEST_S * 1000)
        self._test_timer.timeout.connect(self._finish_test)
        self._poll = QTimer(self, interval=300)
        self._poll.timeout.connect(self._show_custom)
        self._poll.start()
        self._preview_waiting = False
        window.bridge.event.connect(self._on_event)
        self._show_custom()

    def _page(self, *parts: Any) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(18, 18, 18, 12)
        box.setSpacing(11)
        for part in parts:
            if isinstance(part, QWidget):
                box.addWidget(part)
            else:
                box.addLayout(part)
        box.addStretch()
        return page

    def _form(self, *rows: tuple[str, QWidget]) -> QFormLayout:
        form = QFormLayout()
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(18)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        for name, widget in rows:
            form.addRow(name, widget)
        return form

    # Pages
    def _general(self) -> QWidget:
        try:
            names, problem = self.window_.assistant.llm.models(), ""
        except ModelUnavailable as exc:
            names, problem = [], str(exc)
        self.model = _combo([(n, n) for n in names], self.config.model)
        self.startup = QCheckBox("Start Molly when I sign in to Windows", checked=startup.is_enabled())
        parts: list[Any] = [self._form(("Language model", self.model), ("Windows", self.startup)),
                            label("Molly starts quietly in the tray, near the clock.", "dim", wrap=True)]
        if problem:
            parts.append(label(problem, "overdue", wrap=True))
        self.update_check = QCheckBox("Look for a new version once a day", checked=self.config.update_check)
        parts += [label("Updates", "section"),
                  label(f"You have version {__version__}. Checking contacts GitHub and sends nothing about you. Nothing is installed until you say so.", "dim", wrap=True),
                  self.update_check, _row(button("Check for updates", self._check_updates))]
        parts.append(label("Connections", "section"))
        self.claude_history = QCheckBox("Let Molly list and search my Claude Code sessions on this computer", checked=self.config.claude_history)
        self.claude_work = QCheckBox("Let Molly start Claude Code sessions, within my Claude plan's limits", checked=self.config.claude_work)
        parts += [self.claude_history, self.claude_work]
        services = self.window_.assistant.services.all.values()
        parts += [label(f"{i.label}: {s.state.value}. {s.detail}".strip(), "dim", wrap=True) for i in services for s in [i.status()]]
        return self._page(*parts)

    def _check_updates(self) -> None:
        window = self.window_
        self.reject()  # the answer appears in the main window
        window.check_updates(asked=True)

    def _voice_tab(self) -> QWidget:
        piper = [(p.stem, p.stem) for p in sorted((models_dir() / "piper").glob("*.onnx"))]
        self.voice_choice = _combo([("Custom voice", "custom"), *piper, ("Windows built-in voice", "sapi")],
                                   self.config.voice)
        self.speak = _combo([("When I speak, and for reminders", "voice"), ("Always", "always"), ("Never", "off")],
                            self.config.speak)
        self.silent = QCheckBox("Silent mode: never speak, show replies instead", checked=self.config.silent)
        self.custom_status = label("", "dim", wrap=True)
        self.permission = QCheckBox("The person in the recording has agreed to this")
        self.permission.toggled.connect(lambda _: self._show_custom())
        self.choose = button("Choose recording…", self._choose_recording)
        self.remove = button("Remove", self._remove_recording, "quiet")
        self.transcript = QPlainTextEdit()
        self.transcript.setFixedHeight(76)
        self.transcript.setAccessibleName("Exact words in the recording")
        self.transcript_label = label("Words in the recording. Correct any mistakes, because they affect how "
                                      "the voice sounds.", "dim", wrap=True)
        saved = clone.saved_voice()
        self.transcript.setPlainText(saved["text"] if saved else "")
        self.preview_button = button("Preview voice", self._preview)
        self.preview_status = label("", "dim", wrap=True)
        return self._page(
            self._form(("Speak replies", self.speak), ("Class mode", self.silent), ("Voice", self.voice_choice)),
            _row(self.preview_button, self.preview_status),
            label("Custom voice", "section"), self.custom_status, self.permission, _row(self.choose, self.remove),
            self.transcript_label, self.transcript)

    def _microphone(self) -> QWidget:
        try:
            audio.refresh()
            names, default = audio.inputs(), audio.default_input_name()
        except Exception as exc:
            log.warning("Could not list microphones: %s", exc)
            names, default = [], ""
        current = self.config.microphone
        options = [(f"Windows default ({default})" if default else "Windows default", "")]
        options += [(n, n) for n in names]
        if current and current not in names:
            options.append((f"{current} (not connected)", current))
        self.mic = _combo(options, current)
        self.mic.currentIndexChanged.connect(lambda _: self._stop_tests())
        self.meter_button = button("Show level", self._toggle_meter)
        self.level = LevelMeter()
        self.level_text = label("", "dim")
        self.level_text.setMinimumWidth(56)
        self.test_button = button(f"Record {TEST_S} seconds and play back", self._start_test)
        self.ptt = QCheckBox("Hold a key to talk", checked=self.config.push_to_talk)
        keys = [(f"{name} (recommended)" if value == "f8" else name, value) for value, (name, _) in TALK_KEYS.items()]
        if self.config.ptt_key.startswith("vk:"):
            keys.append((talk_key(self.config)[0], self.config.ptt_key))
        self.key = _combo(keys, self.config.ptt_key)
        self.key_note = label("", "dim", wrap=True)
        self.key.currentIndexChanged.connect(lambda _: self._show_key_note())
        self._show_key_note()
        self.find_button = button("Find my key", self._find_key)
        self.ptt_button = button("Test the talk key", self._test_key)
        self.mic_status = label("The microphone is off. It is only used for these tests and while you hold the "
                                "talk key. When you speak, the level should reach the marked part of the bar.", "dim", wrap=True)
        self.mic_status.setMinimumHeight(96)  # room for the longest explanation
        self.mic_status.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.whisper = _combo([("Fastest (base.en)", "base.en"), ("Balanced (small.en)", "small.en"),
                               ("Most accurate, slower (medium.en)", "medium.en")], self.config.whisper_model)
        level_row = QHBoxLayout()
        level_row.addWidget(self.meter_button)
        level_row.addWidget(self.level, 1)
        level_row.addWidget(self.level_text)
        return self._page(
            self._form(("Microphone", self.mic)), level_row, _row(self.test_button), self.mic_status,
            label("Push to talk", "section"), self.ptt, _row(self.key, self.find_button, self.ptt_button),
            self.key_note,
            self._form(("Speech recognition", self.whisper)),
            label("A new speech recognition model is downloaded once, the first time it is used.", "dim", wrap=True))

    def _overlay(self) -> QWidget:
        self.show_overlay = _combo([("Always", "always"), ("Only when Molly's window isn't in front", "background"),
                                    ("Never", "never")], self.config.overlay)
        self.position = _combo([("Top centre", "top"), ("Top left", "top_left"), ("Top right", "top_right"),
                                ("Bottom centre", "bottom")], self.config.overlay_position)
        self.screen_ = _combo([("The screen with the mouse pointer", "cursor"), ("The main screen", "primary")],
                              self.config.overlay_screen)
        self.animate = QCheckBox("Animate the overlay", checked=self.config.animations)
        self.shortcut = QKeySequenceEdit(QKeySequence(self.config.command_key))
        self.shortcut.setMaximumSequenceLength(1)
        self.shortcut.setClearButtonEnabled(True)
        return self._page(
            self._form(("Show the overlay", self.show_overlay), ("Position", self.position), ("Screen", self.screen_),
                       ("Motion", self.animate), ("Type a command", self.shortcut)),
            label("The shortcut opens a small box over any app. Enter sends and Escape closes it. Clear the shortcut "
                  "to turn it off.", "dim", wrap=True))

    # Applying
    def _apply(self) -> None:
        """Copy the choices into the live settings. The running parts share this Config object."""
        c = self.config
        c.model, c.voice, c.speak = self.model.currentData(), self.voice_choice.currentData(), self.speak.currentData()
        c.silent, c.microphone = self.silent.isChecked(), self.mic.currentData()
        c.push_to_talk, c.ptt_key = self.ptt.isChecked(), self.key.currentData()
        c.whisper_model = self.whisper.currentData()
        c.overlay, c.overlay_position = self.show_overlay.currentData(), self.position.currentData()
        c.overlay_screen, c.animations = self.screen_.currentData(), self.animate.isChecked()
        c.claude_history = self.claude_history.isChecked() or self.claude_work.isChecked()
        c.claude_work = self.claude_work.isChecked()
        c.update_check = self.update_check.isChecked()
        c.command_key = self.shortcut.keySequence().toString(QKeySequence.SequenceFormat.PortableText)

    def _fail(self, text: str) -> None:
        self.problem.setText(text)
        self.problem.setVisible(bool(text))

    def _save(self) -> None:
        self._stop_tests()
        self._apply()
        if not self.window_.hotkey.set(self.config.command_key):
            self.tabs.setCurrentIndex(TABS["overlay"])
            self._fail(self.window_.hotkey.error)
            return
        if self.config.voice == "custom" and (problem := self.speaker.clone.problem()):
            self.tabs.setCurrentIndex(TABS["voice"])
            self._fail(f"The custom voice isn't ready. {problem}")
            return
        self._save_transcript()
        try:
            if self.startup.isChecked() != startup.is_enabled():
                startup.set_enabled(self.startup.isChecked())
        except OSError as exc:
            self.tabs.setCurrentIndex(TABS["general"])
            self._fail(f"Windows didn't allow the startup change: {exc}")
            return
        self.config.save()
        claude = self.window_.assistant.claude
        if self.original["claude_history"] and not self.config.claude_history:
            claude.history.clear()  # turning it off also deletes the index
        claude.refresh_soon()
        self.accept()

    def done(self, result: int) -> None:
        self._stop_tests()
        self._poll.stop()
        self.speaker.cancel()
        self.window_.bridge.event.disconnect(self._on_event)
        if not result:
            for name, value in self.original.items():
                setattr(self.config, name, value)
            self.window_.hotkey.set(self.config.command_key)
        if self.config.voice != "custom":
            self.speaker.clone.close()  # don't leave a previewed model on the GPU
        super().done(result)

    # Microphone tests
    def _show_key_note(self) -> None:
        self.key_note.setText(KEY_NOTES.get(self.key.currentData(), "Apps in front will still receive it."))

    def _find_key(self) -> None:
        self._stop_tests()
        self.voice.hotkey.paused = True  # pressing today's talk key mustn't record
        dialog = KeyDialog(self)
        dialog.start()
        if dialog.exec():
            if self.key.findData(dialog.value) < 0:
                self.key.addItem(talk_key(Config(ptt_key=dialog.value))[0], dialog.value)
            self.key.setCurrentIndex(self.key.findData(dialog.value))
        self.voice.hotkey.paused = False

    def _open(self) -> bool:
        self._apply()
        emit = self.window_.bridge.emit_event
        self._meter = Recorder(self.config, lambda level: emit("test_level", {"level": level}))
        try:
            self._meter.start()
        except SpeechError as exc:
            self._meter = None
            self._say(str(exc), bad=True)
            return False
        return True

    def _say(self, text: str, bad: bool = False) -> None:
        self.mic_status.setText(text)
        self.mic_status.setObjectName("overdue" if bad else "dim")
        self.mic_status.style().polish(self.mic_status)

    def _toggle_meter(self) -> None:
        was_on = self.meter_button.text() == "Hide level"
        self._stop_tests()
        if not was_on and self._open():
            self.meter_button.setText("Hide level")
            self._say(f"{self._meter.note} The microphone is on. Say something: speech should reach the marked "
                      f"part, {audio.LOUD_DB:.0f} dB or louder.".strip())
            self._meter_limit.start()

    def _start_test(self) -> None:
        self._stop_tests()
        self.speaker.cancel()
        if self._open():
            self.test_button.setEnabled(False)
            self._say(f"{self._meter.note} Recording. Say a sentence…".strip())
            self._test_timer.start()

    def _finish_test(self) -> None:
        recorder, self._meter = self._meter, None
        sound = recorder.stop()
        self._stop_tests()
        self.speaker.play((audio.boost(sound) * 32767).astype(np.int16), SAMPLE_RATE)
        self._say("Playing it back and working out what you said…")
        self._waiting = sound  # a newer test makes this result stale
        emit, transcriber = self.window_.bridge.emit_event, self.voice.transcriber

        def work() -> None:
            try:
                text, report = hear(transcriber, recorder, sound)
            except Exception as exc:  # recognition is missing or failed; the level can still be judged
                log.warning("Test recognition failed: %s", exc)
                text, report = "", audio.diagnose(sound, recorder.device, mode=recorder.mode)
                report.text += f" Speech recognition failed: {exc}"
            emit("mic_heard", {"sound": sound, "text": text, "report": report})
        threading.Thread(target=work, daemon=True).start()

    def _report(self, sound: np.ndarray, heard: str, report: audio.MicReport) -> None:
        text = report.text
        if report.kind == "ok":
            text += f" Heard: “{heard}”"
        level = audio.measure(sound)
        self._say(f"{text}\nSpeech {level.speech:.0f} dB, background {level.floor:.0f} dB.", report.kind != "ok")

    def _test_key(self) -> None:
        self._stop_tests()
        self._apply()
        self.config.push_to_talk = True
        emit = self.window_.bridge.emit_event
        self.voice.on_test = lambda sound, text, report: emit(
            "key_test", {"sound": sound, "text": text, "report": report})
        self._say(f"Hold {talk_key(self.config)[0]}, say a sentence, then let go. It won't be sent to Molly.")

    def _stop_tests(self) -> None:
        if not hasattr(self, "_test_timer"):  # still being built
            return
        self._test_timer.stop()
        self._meter_limit.stop()
        self._waiting = None
        if self._meter:
            self._meter.stop()
            self._meter = None
            self.mic_status.setText("The microphone is off.")
        self.voice.on_test = None
        self.level.clear()
        self.level_text.setText("")
        self.meter_button.setText("Show level")
        self.test_button.setEnabled(True)
        self.mic_status.setObjectName("dim")
        self.mic_status.style().polish(self.mic_status)

    def _on_event(self, name: str, data: dict[str, Any]) -> None:
        if name == "test_level" or (name == "level" and self.voice.on_test):
            self.level.show_level(data["level"])
            self.level_text.setText(f"{max(self.level.db, -99):.0f} dB")
        elif name == "key_test":
            self._stop_tests()
            self._report(data["sound"], data["text"], data["report"])
        elif name == "mic_heard" and data["sound"] is self._waiting:
            self._report(data["sound"], data["text"], data["report"])
        elif name == "notice":
            if self.voice.on_test:
                self.mic_status.setText(data["text"])
        elif name == "recording_ready":
            self._recording_ready(data)

    # Custom voice
    def _show_custom(self) -> None:
        engine, saved, status = clone.installed_engine(), clone.saved_voice(), self.speaker.clone
        if not engine:
            text = "The voice model isn't installed. Run setup-voice.cmd in the Molly folder, then reopen this window."
        elif saved:
            text = f"Using {saved['source']}, added {saved['added']}. It stays on this computer."
        else:
            text = ("Choose 10 to 15 seconds of one person talking clearly, with no music or noise. The recording "
                    "stays on this computer.")
        if self.choose.text() == "Choose recording…":
            self.custom_status.setText(text)
        self.choose.setEnabled(bool(engine) and self.permission.isChecked() and self.choose.text() == "Choose recording…")
        self.remove.setVisible(bool(saved))
        self.transcript.setVisible(bool(saved))
        self.transcript_label.setVisible(bool(saved))
        if self._preview_waiting:
            if status.status == "ready":
                self._preview_waiting = False
                self.preview_status.setText(f"Loaded in {status.load_seconds:.0f} seconds.")
                self.speaker.say(SAMPLE)
            elif status.status == "failed":
                self._preview_waiting = False
                self.preview_status.setText(f"The custom voice didn't load: {status.detail}")

    def _choose_recording(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a recording", str(Path.home()),
                                              "Audio (*.wav *.mp3 *.m4a *.flac *.ogg *.opus *.aac *.wma *.mp4)")
        if not path:
            return
        self.choose.setText("Reading…")
        self.custom_status.setText("Finding the clearest part and writing down the words…")
        emit = self.window_.bridge.emit_event

        def work() -> None:
            try:
                clip, text = clone.prepare_reference(path, self.voice.transcriber)
                emit("recording_ready", {"clip": clip, "text": text, "source": Path(path).name})
            except (clone.RecordingError, SpeechError) as exc:
                emit("recording_ready", {"problem": str(exc)})
            except Exception as exc:
                log.exception("Could not prepare the recording")
                emit("recording_ready", {"problem": f"That recording couldn't be used: {exc}"})
        threading.Thread(target=work, daemon=True).start()

    def _recording_ready(self, data: dict[str, Any]) -> None:
        self.choose.setText("Choose recording…")
        if "problem" in data:
            self._show_custom()
            self._fail(data["problem"])
            return
        self._fail("")
        self.transcript.setPlainText(data["text"])
        clone.save_voice(data["clip"], data["text"], data["source"])
        self.speaker.clone.close()  # it loaded the previous recording
        self.voice_choice.setCurrentIndex(self.voice_choice.findData("custom"))
        self._show_custom()

    def _save_transcript(self) -> None:
        saved, text = clone.saved_voice(), self.transcript.toPlainText().strip()
        if saved and text and text != saved["text"].strip():
            clone.save_transcript(text)
            self.speaker.clone.close()

    def _remove_recording(self) -> None:
        if QMessageBox.question(self, "Remove custom voice", "Delete Molly's copy of this recording? Your original "
                                "file isn't touched.") != QMessageBox.StandardButton.Yes:
            return
        self.speaker.clone.close()
        clone.remove_voice()
        self.transcript.clear()
        if self.voice_choice.currentData() == "custom":
            self.voice_choice.setCurrentIndex(self.voice_choice.findData(self.config.fallback_voice))
        self._show_custom()

    def _preview(self) -> None:
        self.speaker.cancel()
        self._save_transcript()
        self._apply()
        self.preview_status.setText("")
        if self.config.voice != "custom":
            self.speaker.say(SAMPLE)
            return
        if problem := self.speaker.clone.problem():
            self.preview_status.setText(problem)
            return
        self._preview_waiting = True
        if not self.speaker.clone.ready_or_start():
            self.preview_status.setText("Loading the voice model. This takes up to a minute…")
        self._show_custom()
