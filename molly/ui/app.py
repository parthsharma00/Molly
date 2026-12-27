"""Main window, tray icon, settings, and the bridge from worker threads to Qt."""
from __future__ import annotations

import ctypes
import hashlib
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QMainWindow, QMenu, QMessageBox, QSystemTrayIcon, QVBoxLayout,
    QWidget)

from ..assistant import Assistant
from ..config import Config, data_dir
from ..link import Link, LinkError
from ..llm import ModelUnavailable
from ..store import Store
from ..tools import Tool
from ..update import Update, UpdateProblem, Updater, restart_command
from ..voice.audio import decibels, meter, read_file
from ..voice.controller import VoiceController
from ..voice.stt import SAMPLE_RATE
from ..voice.tts import Speaker
from ..whatsapp import NOTE_LIMIT_S, Transcript, WhatsApp
from .. import __version__
from . import theme
from .business import BusinessPage
from .claude import ClaudePage
from .connect import ChatsPage, PhonePage
from .guide import GuidePage
from .overlay import CommandBox, GlobalHotkey, Overlay, OverlayDirector
from .pages import ActivityPage, ChatPage, MemoryPage, Page, ScrollList, TasksPage, TodayPage, button, label
from .personality import PersonalityPage
from .presence import NavGlow, Pages, Presence, glyph
from .school import SchoolPage
from .settings import SettingsDialog

log = logging.getLogger(__name__)
GROUPS = {"": ("Chat", "Today", "Tasks", "Memory"), "Connections": ("School", "Business", "Claude", "Phone"),
          "About Molly": ("Personality", "Chats", "Activity", "Guide")}
NAMES = {"Claude": "Claude Code", "Chats": "Imported chats"}  # where the button says more than the page's name


class Bridge(QObject):
    """Core code emits from its own threads; Qt delivers here on the UI thread."""
    event = Signal(str, object)

    def emit_event(self, name: str, data: dict[str, Any]) -> None:
        try:
            self.event.emit(name, data)
        except RuntimeError:  # the window is already gone during shutdown
            pass


class MainWindow(QMainWindow):
    def __init__(self, store: Store, config: Config):
        super().__init__()
        self.setWindowTitle("Molly")
        self.resize(1120, 780)
        self.setMinimumSize(800, 520)
        self.store, self.config = store, config
        self.bridge = Bridge()
        self.bridge.event.connect(self._on_event)
        emit = self.bridge.emit_event
        self.speaker = Speaker(
            config, on_state=lambda state: emit("speech", {"state": state}),
            on_caption=lambda text: emit("speech", {"state": "playing", "caption": text}),
            on_level=lambda level, delay: emit("speech_level", {"level": level, "delay": delay}),
            on_error=lambda text: emit("notice", {"text": text}))
        self.assistant = Assistant(store, config, emit, self.speaker)
        self.voice = VoiceController(self.assistant, config, self.speaker, emit)
        self.whatsapp = WhatsApp(store, data_dir() / "whatsapp", self.assistant.control, emit, self._hear_note)
        self.assistant.actions.add(Tool(
            "search_whatsapp", "Search the WhatsApp and Instagram chats and voice notes the user imported. Results open on screen.",
            self._search_whatsapp, {"query": "A few keywords"}, ("query",), read_only=True))
        self._model_problem: str | None = None  # None until the first check
        self.link = Link(store, data_dir() / "sync", emit, lambda: {
            "paused": self.assistant.control.stopped, "model": config.model if self._model_problem == "" else ""})
        self.assistant.scheduler.leave_to_phone = lambda: self.link.running and self.link.seen_within(86_400)
        self._busy = self._quitting = False
        self._speech = self._voice_state = "idle"
        self._settings: SettingsDialog | None = None
        self.overlay, self.command = Overlay(config), CommandBox(config)
        self.director = OverlayDirector(self.overlay, config, lambda: self.isActiveWindow() and self.isVisible())
        self.overlay.stop_clicked.connect(self.stop_reply)
        self.overlay.open_clicked.connect(lambda: (self.go("Chat"), self.bring_up(), self.director.clear()))
        self.command.submitted.connect(self._command)
        self.hotkey = GlobalHotkey(self._command_key)
        self.updater, self.update_ready = Updater(), None
        self._update_busy, self._update_checked = "", 0.0
        self._build()
        self._build_tray()
        self._show_stopped(self.assistant.control.stopped)
        self.go("Chat")

    def start(self) -> None:
        self.speaker.start()
        self.assistant.start_daily()
        self.assistant.start()
        self.voice.start()
        if not self.hotkey.set(self.config.command_key):
            self.show_notice(f"The typed command shortcut is off. {self.hotkey.error} Change it in Settings.")
        if self.config.phone_sync:
            self.set_phone_sync(True)
        self._timer = QTimer(self, interval=30_000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._tick()
        if not self.store.get_meta("guide_seen"):
            self.store.set_meta("guide_seen", "1")
            self.go("Guide")
        threading.Thread(target=self.assistant.preload_model, name="model-load", daemon=True).start()

    # Layout
    def _build(self) -> None:
        side = QFrame(objectName="side")
        side.setFixedWidth(226)
        nav = QVBoxLayout(side)
        nav.setContentsMargins(14, 22, 14, 16)
        nav.setSpacing(4)
        brand = label("Molly", "brand")
        brand.setContentsMargins(12, 0, 0, 0)
        nav.addWidget(brand)
        self.presence = Presence(self.config, 40)
        nav.addWidget(self.presence)
        self.status = label("Checking the model…", "dim", wrap=True)
        self.status.setContentsMargins(12, 0, 0, 10)
        nav.addWidget(self.status)
        self.chat, self.today = ChatPage(self.assistant), TodayPage(self.assistant)
        self.chats_page = ChatsPage(self.assistant, self.whatsapp)
        self.personality = PersonalityPage(self.assistant, self.whatsapp, self.speaker)
        self.phone = PhonePage(self.assistant, self.link, self.set_phone_sync)
        guide = GuidePage(self.assistant, self._try, self.go, self.open_settings, lambda: len(self.link.peers()))
        # The names that go() takes. GROUPS has their order.
        self.by_name: dict[str, Page] = {
            "Chat": self.chat,
            "Today": self.today,
            "Tasks": TasksPage(self.assistant),
            "School": SchoolPage(self.assistant),
            "Business": BusinessPage(self.assistant),
            "Memory": MemoryPage(self.assistant),
            "Activity": ActivityPage(self.assistant),
            "Claude": ClaudePage(self.assistant),
            "Chats": self.chats_page,
            "Personality": self.personality,
            "Phone": self.phone,
            "Guide": guide,
        }
        self.pages = Pages(self.config)
        self.nav: dict[str, QWidget] = {}
        links = ScrollList(spacing=1)  # scrolls when the window is short
        for group, names in GROUPS.items():
            if group:
                title = label(group, "group")
                title.setContentsMargins(12, 12, 0, 3)
                links.add(title)
            for name in names:
                self.pages.addWidget(self.by_name[name])
                b = button(NAMES.get(name, name), lambda name=name: self.go(name), "nav")
                b.setCheckable(True)
                self.nav[name] = b
                if (i := len(self.nav)) <= 9:
                    b.setShortcut(f"Ctrl+{i}")
                    b.setToolTip(f"Ctrl+{i}")
                links.add(b)
        links.box.setContentsMargins(0, 0, 0, 0)
        self.glow = NavGlow(links.widget(), self.config)
        nav.addWidget(links, 1)
        self.update_button = button("Update Molly", self.show_update, "primary")
        self.update_button.hide()
        nav.addWidget(self.update_button)
        self.settings_button = button("Settings", lambda: self.open_settings(), "nav")
        nav.addWidget(self.settings_button)
        self.stop_button = button("Stop", self.toggle_stop, "stop")
        self.stop_button.setShortcut("Ctrl+.")
        nav.addSpacing(6)
        nav.addWidget(self.stop_button)

        self.banner = QFrame(objectName="banner")
        row = QHBoxLayout(self.banner)
        row.setContentsMargins(30, 10, 20, 10)
        row.addWidget(label("Molly is paused. Requests, voice and reminders are on hold until you resume.", wrap=True), 1)
        row.addWidget(button("Resume", self.assistant.control.resume))
        self.notice = label("", "notice", wrap=True)
        self.notice.hide()
        self._notice_timer = QTimer(self, singleShot=True, interval=8000)
        self._notice_timer.timeout.connect(self.notice.hide)
        notice_box = QVBoxLayout()
        notice_box.setContentsMargins(30, 0, 30, 14)
        notice_box.addWidget(self.notice)

        main = QVBoxLayout()
        main.setSpacing(0)
        main.addWidget(self.banner)
        main.addWidget(self.pages, 1)
        main.addLayout(notice_box)
        root = QWidget(objectName="page")
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(side)
        outer.addLayout(main, 1)
        self.setCentralWidget(root)
        self.chat.guide.connect(lambda: self.go("Guide"))
        self._show_icons()
        QApplication.instance().styleHints().colorSchemeChanged.connect(self._show_icons)
        self.chat.refused.connect(lambda: self.show_notice("Molly is paused. Press Resume, then send again."))

    def _show_icons(self) -> None:
        for name, b in {**self.nav, "Settings": self.settings_button}.items():
            b.setIcon(glyph(name))
            b.setIconSize(QSize(18, 18))

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(theme.icon(), self)
        self.tray.setToolTip("Molly")
        menu = QMenu(self)
        self.tray_status = menu.addAction("Molly is ready")
        self.tray_status.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Open Molly", self.bring_up)
        menu.addAction("Voice settings", lambda: self.open_settings("voice"))
        self.tray_silent = menu.addAction("Silent mode")
        self.tray_silent.setCheckable(True)
        self.tray_silent.setChecked(self.config.silent)
        self.tray_silent.triggered.connect(self.set_silent)
        menu.addSeparator()
        self.tray_pause = menu.addAction("Pause", lambda: self.assistant.control.stop())
        self.tray_resume = menu.addAction("Resume", lambda: self.assistant.control.resume())
        menu.addSeparator()
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda why: self.bring_up() if why == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.messageClicked.connect(self.bring_up)
        self.tray.show()

    # Actions
    def go(self, name: str) -> None:
        self.pages.show_page(self.by_name[name])
        self.glow.follow(self.nav[name])
        for other, b in self.nav.items():
            b.setChecked(other == name)
        self.pages.currentWidget().refresh()
        if name == "Chat":
            self.chat.input.setFocus()

    def _try(self, phrase: str) -> None:
        self.go("Chat")
        self.chat.search.clear()
        self.chat.suggest(phrase)

    # Updates
    def check_updates(self, asked: bool = False) -> None:
        """Once a day, or when the user asks. Only an answer the user asked for reports a problem."""
        if self._update_busy:
            return
        self._update_busy, self._update_checked = "checking", time.monotonic()

        def work() -> None:
            found, problem = None, ""
            try:
                found = self.updater.check()
            except UpdateProblem as exc:
                problem = str(exc)
            except Exception:
                log.exception("Update check failed")
                problem = "Molly couldn't look for updates. The log has the details."
            self.bridge.emit_event("update_found", {"update": found, "problem": problem, "asked": asked})
        threading.Thread(target=work, name="update-check", daemon=True).start()

    def show_update(self) -> None:
        update: Update | None = self.update_ready
        if not update or self._update_busy:
            return
        box = QMessageBox(QMessageBox.Icon.NoIcon, "Update Molly", "A new version of Molly is ready", parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setInformativeText("What's new:\n" + "\n".join(f"•  {c}" for c in update.changes)
                               + "\n\nMolly will restart. Anything she's doing now will stop, and your data stays as it is.")
        install = box.addButton("Update and restart", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not install:
            return
        self._update_busy = "installing"
        self.update_button.setEnabled(False)
        self.update_button.setText("Updating…")

        def work() -> None:
            problem = ""
            try:
                self.updater.install(update)
            except UpdateProblem as exc:
                problem = str(exc)
            except Exception:
                log.exception("Update failed")
                problem = "The update didn't finish. The log has the details."
            self.bridge.emit_event("updated", {"problem": problem})
        threading.Thread(target=work, name="update", daemon=False).start()

    def _on_update_found(self, data: dict[str, Any]) -> None:
        self._update_busy = ""
        if not data["problem"]:
            self.update_ready = data["update"]
        self.update_button.setVisible(self.update_ready is not None)
        if data["asked"]:
            if data["problem"]:
                self.show_notice(data["problem"])
            elif self.update_ready:
                self.show_update()
            else:
                self.show_notice(f"You have the newest version of Molly, {__version__}.")

    def _on_updated(self, data: dict[str, Any]) -> None:
        self._update_busy = ""
        self.update_button.setEnabled(True)
        self.update_button.setText("Update Molly")
        if data["problem"]:
            self.show_notice(data["problem"])
            return
        subprocess.Popen(restart_command(), creationflags=subprocess.DETACHED_PROCESS, close_fds=True)
        self.quit()

    def toggle_stop(self) -> None:
        control = self.assistant.control
        control.resume() if control.stopped else control.stop()

    def stop_reply(self) -> None:
        """The overlay's Stop: end this answer, but stay ready for the next one."""
        self.director.clear()
        threading.Thread(target=self.assistant.interrupt, daemon=True).start()

    def set_silent(self, on: bool) -> None:
        self.config.silent = on
        self.config.save()
        if on:
            self.speaker.cancel()

    def set_phone_sync(self, on: bool) -> None:
        if on:
            try:
                self.link.start(self.config.phone_port)
            except LinkError as exc:
                self.show_notice(str(exc))
        else:
            self.link.stop()
        if not on or self.link.running:
            self.config.phone_sync = on
            self.config.save()

    def _hear_note(self, path: Path, token) -> tuple[float, Transcript]:
        audio = read_file(str(path), SAMPLE_RATE, NOTE_LIMIT_S)
        text, unsure = self.voice.transcriber.note(audio, token.check)
        return len(audio) / SAMPLE_RATE, Transcript(text, unsure)

    def _search_whatsapp(self, source: str, query: str) -> str:
        """The matches open on screen. Quoting them in a reply would sync them to the phone."""
        found = len(self.whatsapp.search(query))
        if not found:
            return f"Nothing in your imported chats matches '{query}'."
        if source != "phone":
            self.bridge.emit_event("show_whatsapp", {"query": query})
        return f"Found {found} match{'es' if found != 1 else ''} for '{query}'. See the Imported chats page on Windows."

    def _command_key(self) -> None:
        self.command.toggle()

    def _command(self, text: str) -> None:
        if not self.assistant.submit(text, "command"):
            self.bridge.emit_event("notice", {"text": "Molly is paused. Choose Resume in the tray menu first."})

    def open_settings(self, tab: str = "general") -> None:
        if self._settings:
            self._settings.raise_()
            self._settings.activateWindow()
            return
        self._settings = dialog = SettingsDialog(self, tab)
        saved = dialog.exec()
        self._settings = None
        dialog.deleteLater()
        self.tray_silent.setChecked(self.config.silent)
        self.chat.show_talk_key()
        if saved:
            if self.config.silent:
                self.speaker.cancel()
            threading.Thread(target=self.voice._preload, daemon=True).start()
            self._tick()

    def show_notice(self, text: str) -> None:
        self.notice.setText(text)
        self.notice.show()
        self._notice_timer.start()

    def bring_up(self) -> None:
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        if self._quitting or not self.tray.isVisible():
            event.accept()
            self.quit()
            return
        event.ignore()
        self.hide()
        if not self.store.get_meta("tray_explained"):
            self.store.set_meta("tray_explained", "1")
            self.tray.showMessage("Molly is still running", "Reminders and push to talk stay on. "
                                  "To quit, right-click the Molly icon near the clock.", theme.icon())

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self.tray.hide()
        self.hide()
        self.hotkey.set("")
        self.command.hide()
        self.overlay.hide()
        self.link.stop()
        self.whatsapp.cancel()
        self.voice.close()
        self.speaker.close()  # also ends the custom voice process
        self.assistant.close()
        self.assistant.llm.unload()  # Ollama itself keeps running, but gives the GPU memory back
        QApplication.quit()

    # Status and events
    def _tick(self) -> None:
        """Every 30 seconds: recheck the model, and keep "overdue" and "today" current."""
        threading.Thread(target=self._check_model, daemon=True).start()
        if self.config.update_check and (not self._update_checked or time.monotonic() - self._update_checked > 86_400):
            self.check_updates()
        if self.isVisible() and self.pages.currentWidget() is self.today:
            self.today.refresh()

    def _check_model(self) -> None:
        try:
            self.assistant.llm.check()
            self.bridge.emit_event("model", {"problem": ""})
        except ModelUnavailable as exc:
            self.bridge.emit_event("model", {"problem": str(exc)})
        except Exception as exc:
            log.exception("Model check failed")
            self.bridge.emit_event("model", {"problem": str(exc)})

    def _state(self) -> str:
        if self.assistant.control.stopped:
            return "paused"
        if self._voice_state == "listening":
            return "listening"
        if self._speech == "playing":
            return "speaking"
        busy = self._busy or self._voice_state == "transcribing" or self._speech == "preparing"
        return "processing" if busy else "ready"

    def _show_status(self) -> None:
        problem = self._model_problem
        state = self._state()
        if state != "ready":
            text = {"paused": "Paused", "listening": "Listening", "processing": "Working…", "speaking": "Speaking"}[state]
        elif problem:
            text = "Model offline. Commands still work."
        else:
            text = "Ready"
        self.status.setText(text)
        for ribbon in (self.presence, self.chat.start.presence):
            ribbon.set_state(state)
        busy = state in ("listening", "processing", "speaking")
        if self.stop_button.property("busy") != busy:
            self.stop_button.setProperty("busy", busy)
            self.stop_button.style().unpolish(self.stop_button)
            self.stop_button.style().polish(self.stop_button)
        self.status.setToolTip(problem or f"Language model: {self.config.model}")
        self.tray_status.setText(f"Molly is {state}")
        self.tray.setToolTip(f"Molly is {state}")
        self.tray.setIcon(theme.icon(state))

    def _show_level(self, level: float) -> None:
        self.presence.set_level(level)
        self.chat.start.presence.set_level(level)

    def _show_stopped(self, stopped: bool) -> None:
        self.banner.setVisible(stopped)
        self.stop_button.setText("Resume" if stopped else "Stop")
        self.stop_button.setObjectName("primary" if stopped else "stop")
        self.stop_button.setToolTip("Ctrl+.")
        self.stop_button.setShortcut("Ctrl+.")  # changing the text clears the shortcut
        self.stop_button.style().unpolish(self.stop_button)
        self.stop_button.style().polish(self.stop_button)
        self.tray_pause.setEnabled(not stopped)
        self.tray_resume.setEnabled(stopped)
        self._show_status()

    def _on_event(self, name: str, data: dict[str, Any]) -> None:
        self.director.on_event(name, data)
        if name == "message":
            self.chat.on_message(data)
        elif name == "reply_start":
            self.chat.on_reply_start(data["conversation_id"])
        elif name == "reply_delta":
            self.chat.on_reply_delta(data["text"])
        elif name == "reply_reset":
            self.chat.on_reply_reset()
        elif name == "reply_done":
            self.chat.on_reply_done()
        elif name == "changed":
            if self.pages.currentWidget() is not self.chat:
                self.pages.currentWidget().refresh()
        elif name == "busy":
            self._busy = data["busy"]
            self._show_status()
        elif name == "speech":
            self._speech = data["state"]
            self._show_status()
        elif name == "model":
            self._model_problem = data["problem"]
            self._show_status()
        elif name == "whatsapp":
            self.chats_page.on_progress(data)
            self.personality.on_progress(data)
        elif name == "show_whatsapp":
            self.chats_page.find(data["query"])
            self.go("Chats")
            self.bring_up()
        elif name == "synced":
            self.assistant.start_remote_jobs()
            if data["applied"]:
                self.chat.on_synced()
                if self.pages.currentWidget() is not self.chat:
                    self.pages.currentWidget().refresh()
        elif name == "link":
            if self.pages.currentWidget() is self.phone:
                self.phone.refresh()
        elif name == "stopped":
            self._show_stopped(data["stopped"])
        elif name == "voice_state":
            self._voice_state = data["state"]
            self.chat.set_voice_state(data["state"])
            self._show_status()
        elif name == "level":
            self.chat.set_level(data["level"])
            self._show_level(meter(float(decibels(data["level"]))))
        elif name == "speech_level":
            QTimer.singleShot(int(data["delay"] * 1000), self, lambda: self._show_level(data["level"] * 1.8))  # when it is heard
        elif name == "update_found":
            self._on_update_found(data)
        elif name == "updated":
            self._on_updated(data)
        elif name == "notice":
            self.show_notice(data["text"])
            if not self.isActiveWindow() and self.config.overlay == "never" and not self._settings:
                self.tray.showMessage("Molly", data["text"], theme.icon())
        elif name == "notice_item":  # something a scheduled check found
            self.tray.showMessage(data["title"], data["detail"] or " ", theme.icon(), 15_000)
        elif name == "claude":  # work Molly gave to Claude Code has ended
            self.tray.showMessage("Claude Code", data["text"], theme.icon(), 15_000)
        elif name == "reminder":
            self.tray.showMessage("Reminder", data["text"], theme.icon(), 15_000)


def _already_running(name: str, show: bool) -> bool:
    """Ask a running copy to come forward. Two copies would fire every reminder twice."""
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(500):
        return False
    if show:
        socket.write(b"show")
        socket.waitForBytesWritten(500)
    return True


def run() -> int:
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Molly.Assistant")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Molly")
    app.setWindowIcon(theme.icon())
    app.setQuitOnLastWindowClosed(False)
    folder = data_dir()
    name = "molly-" + hashlib.sha256(str(folder.resolve()).lower().encode()).hexdigest()[:16]
    background = "--background" in sys.argv
    if _already_running(name, not background):
        return 0
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    server.listen(name)
    theme.apply(app)
    app.styleHints().colorSchemeChanged.connect(lambda _: theme.apply(app))
    try:
        store = Store(folder / "molly.db")
    except Exception as exc:
        log.exception("Could not open the database")
        QMessageBox.critical(None, "Molly", f"Molly could not open its database.\n\n{exc}\n\n"
                             f"Daily backups are in:\n{folder / 'backups'}")
        return 1
    try:
        store.backup(folder / "backups")
    except Exception:
        log.exception("Backup failed")
    window = MainWindow(store, Config.load())

    def second_copy() -> None:
        connection = server.nextPendingConnection()
        connection.readyRead.connect(window.bring_up)
        connection.disconnected.connect(connection.deleteLater)
        if connection.bytesAvailable():
            window.bring_up()
    server.newConnection.connect(second_copy)
    if not background:
        window.show()
    window.start()
    code = app.exec()
    store.close()
    return code
