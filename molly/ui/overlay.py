"""The floating pill, and the small box for typing a command from any app.

The pill never takes keyboard focus. It is one fixed, transparent window in which the pill
is painted and animated; Windows passes clicks on the transparent part to whatever is below.
"""
from __future__ import annotations

import ctypes
import math
import time
from collections import deque
from ctypes import wintypes

from PySide6.QtCore import (QAbstractNativeEventFilter, QEasingCurve, QEvent, QPointF, QRect, QRectF, Qt,
                            QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ..config import Config
from ..voice.audio import LOUD_DB, decibels, meter

PILL, EDGE = QColor(17, 20, 19, 246), QColor(255, 255, 255, 30)
TEXT, DIM, ACCENT = QColor("#eef3f0"), QColor("#9fada6"), QColor("#7fd1ae")
WIDTH, HEIGHT, MARGIN = 500, 340, 10
SIZES = {"listening": (228, 44), "thinking": (132, 40), "speaking": (400, 48), "reply": (400, 48),
         "done": (108, 40), "notice": (440, 64)}
BARS = 22

STYLE = """
* { color: #eef3f0; font-family: "Segoe UI Variable Text"; font-size: 14px; background: transparent; border: none; }
QPushButton { background: rgba(255,255,255,26); border-radius: 13px; padding: 4px 13px; min-height: 18px; }
QPushButton:hover { background: rgba(255,255,255,48); }
QPushButton#stop { color: #f2857b; }
QLabel#heard { color: #9fada6; }
QScrollBar:vertical { width: 7px; background: transparent; }
QScrollBar::handle:vertical { background: rgba(255,255,255,60); border-radius: 3px; min-height: 24px; }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page { background: none; height: 0; }
"""


def _font(size: float = 10.5, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    font = QFont("Segoe UI Variable Text")
    font.setPointSizeF(size)
    font.setWeight(weight)
    return font


def animations_on(config: Config) -> bool:
    """Also respects the "Animation effects" switch in Windows accessibility settings."""
    system = wintypes.BOOL(True)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(system), 0)
    return config.animations and bool(system)


def place(widget: QWidget, config: Config) -> None:
    """Move a window to the chosen edge of the chosen screen."""
    screen = (QGuiApplication.screenAt(QCursor.pos()) if config.overlay_screen == "cursor" else None) \
        or QGuiApplication.primaryScreen()
    area, position = screen.availableGeometry(), config.overlay_position
    x = {"top_left": area.left() + 8, "top_right": area.right() - widget.width() - 8}.get(
        position, area.center().x() - widget.width() // 2)
    y = area.bottom() - widget.height() - 4 if position == "bottom" else area.top() + 4
    widget.move(x, y)


class Overlay(QWidget):
    stop_clicked = Signal()
    open_clicked = Signal()

    def __init__(self, config: Config):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Molly overlay")
        self.setFixedSize(WIDTH, HEIGHT)
        self.setStyleSheet(STYLE)
        self.config = config
        self.state, self.expanded = "hidden", False
        self.caption = self.heard = self.reply_text = ""
        self._levels = deque([0.0] * BARS, maxlen=BARS)
        self._shown = [0.0] * BARS
        self._loudest, self._ticks, self._since = 0.0, 0, 0.0
        self._rect, self._opacity = QRectF(), 0.0
        self._from = self._to = (QRectF(), 0.0)
        self._move = QVariantAnimation(self, startValue=0.0, endValue=1.0)
        self._move.valueChanged.connect(self._step)
        self._move.finished.connect(self._settled)
        self._frame = QTimer(self, interval=33)
        self._frame.timeout.connect(self._tick)
        self._leave = QTimer(self, singleShot=True)
        self._leave.timeout.connect(self._time_up)
        self._build()

    def _build(self) -> None:
        self.stop_button = QPushButton("Stop", self, objectName="stop")
        self.stop_button.setToolTip("Stop this reply")
        self.stop_button.clicked.connect(self.stop_clicked)
        self.panel = QWidget(self)
        box = QVBoxLayout(self.panel)
        box.setContentsMargins(20, 16, 14, 12)
        self.heard_label = QLabel(objectName="heard", wordWrap=True)
        self.heard_label.setTextFormat(Qt.TextFormat.PlainText)
        self.reply_label = QLabel(wordWrap=True)
        self.reply_label.setTextFormat(Qt.TextFormat.MarkdownText)
        self.reply_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll = QScrollArea(widgetResizable=True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.reply_label)
        row = QHBoxLayout()
        for text, action in (("Open Molly", self.open_clicked.emit), ("Collapse", self.toggle)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, action=action: action())
            row.addWidget(b)
        row.addStretch()
        self.panel_stop = QPushButton("Stop", objectName="stop")
        self.panel_stop.clicked.connect(self.stop_clicked)
        row.addWidget(self.panel_stop)
        box.addWidget(self.heard_label)
        box.addWidget(scroll, 1)
        box.addLayout(row)
        self.panel.hide()
        self.stop_button.hide()

    # What to show
    def listening(self) -> None:
        self.caption = self.heard = self.reply_text = ""
        self.expanded = False
        self._levels.extend([0.0] * BARS)
        self._go("listening")

    def thinking(self) -> None:
        self._go("thinking")

    def speaking(self, caption: str) -> None:
        self.caption = caption
        self._go("speaking")

    def set_text(self, heard: str | None = None, reply: str | None = None) -> None:
        self.heard = self.heard if heard is None else heard
        self.reply_text = self.reply_text if reply is None else reply
        self._fill_panel()

    def reply(self) -> None:
        """Show an unspoken answer for long enough to read."""
        self.caption = " ".join(self.reply_text.replace("**", "").split())
        self._go("reply", 2500 + min(len(self.caption), 90) * 45)

    def done(self) -> None:
        self._go("done", 1000)

    def notice(self, text: str) -> None:
        self.caption, self.expanded = text, False
        self._go("notice", 2000 + min(len(text), 260) * 45)

    def level(self, value: float) -> None:
        self._loudest = max(self._loudest, min(1.0, math.sqrt(max(value, 0.0)) * 1.9))

    def mic_level(self, rms: float) -> None:
        """The microphone's level, on the same decibel scale the checks use."""
        self._loudest = max(self._loudest, meter(float(decibels(rms))))

    def dismiss(self) -> None:
        self._leave.stop()
        if self.state != "hidden":
            self.state, self.expanded = "hidden", False
            self._animate()

    def toggle(self) -> None:
        if self.state in ("hidden", "listening", "notice"):
            return
        self.expanded = not self.expanded
        self._fill_panel()
        self._animate()
        if self.state in ("reply", "done"):
            self._leave.start(8000 if self.expanded else 1500)

    # Moving between states
    def _go(self, state: str, leave_after: int = 0) -> None:
        self._leave.stop()
        changed, self.state = state != self.state, state
        if self._opacity == 0 or not self.isVisible():
            place(self, self.config)
            self._rect = self._shape(0.72)
            self.show()
            self._frame.start()
            changed = True
        if state == "thinking" and changed:
            self._since = time.monotonic()
        if changed:
            self._animate()
        if leave_after:
            self._leave.start(leave_after)
        self.update()

    def _time_up(self) -> None:
        if self.underMouse():  # someone is reading or about to click
            self._leave.start(1200)
        else:
            self.dismiss()

    def _shape(self, scale: float = 1.0) -> QRectF:
        if self.expanded:
            text = self.reply_label.heightForWidth(420) + (self.heard_label.heightForWidth(420) if self.heard else 0)
            width, height = 480, min(max(text + 92, 130), HEIGHT - 2 * MARGIN)
        else:
            width, height = SIZES.get(self.state, SIZES["done"])
            if self.state == "notice":
                rect = QFontMetrics(_font()).boundingRect(QRect(0, 0, width - 40, 400),
                                                          Qt.TextFlag.TextWordWrap, self.caption)
                height = rect.height() + 26
        width, height = width * scale, height * scale
        position = self.config.overlay_position
        x = {"top_left": MARGIN, "top_right": WIDTH - MARGIN - width}.get(position, (WIDTH - width) / 2)
        y = HEIGHT - MARGIN - height if position == "bottom" else MARGIN
        return QRectF(x, y, width, height)

    def _animate(self) -> None:
        self.panel.hide()
        self.stop_button.hide()
        hiding = self.state == "hidden"
        self._from = (QRectF(self._rect), self._opacity)
        self._to = (self._shape(0.72), 0.0) if hiding else (self._shape(), 1.0)
        self._move.stop()
        if animations_on(self.config):
            self._move.setDuration(180 if hiding else 240)
            self._move.setEasingCurve(QEasingCurve.Type.InCubic if hiding else QEasingCurve.Type.OutCubic)
            self._move.start()
        else:
            self._step(1.0)
            self._settled()

    def _step(self, t: float) -> None:
        (a, oa), (b, ob) = self._from, self._to
        self._rect = QRectF(*(p + (q - p) * t for p, q in zip(a.getRect(), b.getRect())))
        self._opacity = oa + (ob - oa) * t
        self.update()

    def _settled(self) -> None:
        if self.state == "hidden":
            self._frame.stop()
            self.hide()
            return
        rect = self._rect.toRect()
        busy = self.state in ("thinking", "speaking")
        if self.expanded:
            self.panel.setGeometry(rect)
            self.panel_stop.setVisible(busy)
            self.panel.show()
        elif self.state == "speaking":
            self.stop_button.adjustSize()
            self.stop_button.move(rect.right() - self.stop_button.width() - 9,
                                  rect.center().y() - self.stop_button.height() // 2 + 1)
            self.stop_button.show()

    def _fill_panel(self) -> None:
        self.heard_label.setText(self.heard)
        self.heard_label.setVisible(bool(self.heard))
        self.reply_label.setText(self.reply_text or "Thinking…")

    def mouseReleaseEvent(self, event) -> None:
        if self._rect.contains(event.position()):
            if self.state == "notice":
                self.dismiss()
            else:
                self.toggle()

    # Drawing
    def _tick(self) -> None:
        self._ticks += 1
        if self._ticks % 2 == 0:
            self._levels.append(self._loudest)
            self._loudest = 0.0
        for i, target in enumerate(self._levels):
            self._shown[i] += (target - self._shown[i]) * 0.55
        if self.state in ("listening", "thinking", "speaking"):
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(self._opacity)
        radius = min(self._rect.height() / 2, 24)
        p.setPen(QPen(EDGE, 1))
        p.setBrush(PILL)
        p.drawRoundedRect(self._rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        if self.expanded or self.state == "hidden":
            return
        p.setClipRect(self._rect)
        r, middle = self._rect, Qt.AlignmentFlag.AlignVCenter
        p.setFont(_font(weight=QFont.Weight.Medium if self.state != "speaking" else QFont.Weight.Normal))
        p.setPen(TEXT)
        if self.state == "listening":
            self._wave(p, r.left() + 20, 92)
            p.drawText(r.adjusted(128, 0, -12, 0), middle, "Listening")
        elif self.state == "thinking":
            self._dots(p, r.left() + 24)
            long_wait = time.monotonic() - self._since > 8
            p.drawText(r.adjusted(52, 0, -6, 0), middle, "Still on it" if long_wait else "Thinking")
        elif self.state == "speaking":
            self._wave(p, r.left() + 20, 52, bars=12)
            self._line(p, r.adjusted(86, 0, -76, 0))
        elif self.state == "reply":
            p.setBrush(ACCENT)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(r.left() + 24, r.center().y()), 3.5, 3.5)
            p.setPen(TEXT)
            self._line(p, r.adjusted(40, 0, -20, 0))
        elif self.state == "done":
            y, x = r.center().y(), r.left() + 24
            p.setPen(QPen(ACCENT, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPolyline([QPointF(x - 5, y), QPointF(x - 1, y + 4), QPointF(x + 6, y - 5)])
            p.setPen(TEXT)
            p.drawText(r.adjusted(42, 0, -6, 0), middle, "Done")
        elif self.state == "notice":
            p.drawText(r.adjusted(20, 0, -20, 0), middle | Qt.TextFlag.TextWordWrap, self.caption)

    def _line(self, p: QPainter, rect: QRectF) -> None:
        text = p.fontMetrics().elidedText(self.caption, Qt.TextElideMode.ElideRight, int(rect.width()))
        p.drawText(rect, Qt.AlignmentFlag.AlignVCenter, text)

    def _wave(self, p: QPainter, left: float, width: float, bars: int = BARS) -> None:
        step, y = width / bars, self._rect.center().y()
        p.setPen(QPen(ACCENT, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for i, level in enumerate(self._shown[-bars:]):
            half = 1 + level * 11
            x = left + (i + 0.5) * step
            color = QColor(ACCENT)
            if self.state == "listening" and level < meter(LOUD_DB):
                color.setAlphaF(0.45)  # moving, but too quiet
            p.setPen(QPen(color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(x, y - half), QPointF(x, y + half))
        p.setPen(TEXT)

    def _dots(self, p: QPainter, left: float) -> None:
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        moving = animations_on(self.config)
        for i in range(3):
            glow = (math.sin(time.monotonic() * 5 - i * 0.9) + 1) / 2 if moving else 0.7
            color = QColor(ACCENT)
            color.setAlphaF(0.3 + 0.7 * glow)
            p.setBrush(color)
            p.drawEllipse(QPointF(left + i * 8, self._rect.center().y()), 2.6, 2.6)
        p.restore()


class CommandBox(QWidget):
    """Type to Molly without opening the window. Enter sends, Escape or clicking away closes."""
    submitted = Signal(str)

    def __init__(self, config: Config):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Molly command")
        self.setFixedSize(500, 72)
        self.setStyleSheet(STYLE + "QLineEdit { font-size: 15px; selection-background-color: #2f6b53; }")
        self.config = config
        self._previous = 0
        self.input = QLineEdit(self)
        self.input.setGeometry(QRect(34, 14, 432, 44))
        self.input.setAccessibleName("Command for Molly")
        self.input.setPlaceholderText("Ask Molly, or add a task or reminder")
        self.input.returnPressed.connect(self._send)

    def toggle(self) -> None:
        if self.isVisible():
            self.dismiss()
            return
        self._previous = ctypes.windll.user32.GetForegroundWindow()
        place(self, self.config)
        self.show()
        self.raise_()
        self.activateWindow()
        ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
        self.input.setFocus()
        self.input.selectAll()

    def dismiss(self) -> None:
        """Close and give the keyboard back to the app that had it."""
        had_focus = self.isActiveWindow()
        self.hide()
        if had_focus and self._previous:
            ctypes.windll.user32.SetForegroundWindow(self._previous)

    def _send(self) -> None:
        text = self.input.text().strip()
        if text:
            self.input.clear()
            self.dismiss()
            self.submitted.emit(text)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.input.clear()
            self.dismiss()
        else:
            super().keyPressEvent(event)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.ActivationChange and self.isVisible() and not self.isActiveWindow():
            self.hide()  # what was typed is kept for next time

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(127, 209, 174, 130), 1.2))
        p.setBrush(PILL)
        p.drawRoundedRect(QRectF(10.5, 10.5, self.width() - 21, 51), 25, 25)


class GlobalHotkey(QAbstractNativeEventFilter):
    """A system-wide shortcut. Windows refuses it if another app already uses it."""
    ID, WM_HOTKEY = 0x4D4F, 0x0312

    def __init__(self, on_press):
        super().__init__()
        self.on_press, self.error = on_press, ""
        QGuiApplication.instance().installNativeEventFilter(self)

    def set(self, shortcut: str) -> bool:
        user32 = ctypes.windll.user32
        user32.UnregisterHotKey(None, self.ID)
        self.error = ""
        if not shortcut:
            return True
        parsed = self._parse(shortcut)
        if not parsed:
            self.error = f"{shortcut} can't be used. Combine Ctrl, Alt or Shift with a letter, number, F-key or Space."
        elif not user32.RegisterHotKey(None, self.ID, parsed[0] | 0x4000, parsed[1]):
            self.error = f"Another app is already using {shortcut}. Choose a different shortcut."
        return not self.error

    @staticmethod
    def _parse(shortcut: str) -> tuple[int, int] | None:
        sequence = QKeySequence(shortcut)
        if sequence.count() != 1:
            return None
        combo = sequence[0]
        held, key, flags = combo.keyboardModifiers(), combo.key().value, 0
        for modifier, flag in ((Qt.KeyboardModifier.AltModifier, 1), (Qt.KeyboardModifier.ControlModifier, 2),
                               (Qt.KeyboardModifier.ShiftModifier, 4), (Qt.KeyboardModifier.MetaModifier, 8)):
            flags |= flag if held & modifier else 0
        f1, f12 = Qt.Key.Key_F1.value, Qt.Key.Key_F12.value
        if f1 <= key <= f12:
            return flags, 0x70 + key - f1
        if flags & ~4 and (key == 0x20 or 0x30 <= key <= 0x39 or 0x41 <= key <= 0x5A):
            return flags, key
        return None

    def nativeEventFilter(self, kind, message):
        if kind == b"windows_generic_MSG" or kind == b"windows_dispatcher_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == self.WM_HOTKEY and msg.wParam == self.ID:
                self.on_press()
                return True, 0
        return False, 0


class OverlayDirector:
    """Decides what the pill shows, from the same events the main window gets."""

    def __init__(self, overlay: Overlay, config: Config, window_in_front):
        self.overlay, self.config, self.window_in_front = overlay, config, window_in_front
        self.active = self.heard_pending = False  # a request being shown; one accepted but not begun
        self.speech, self.will_speak = "idle", False

    def _wanted(self) -> bool:
        return self.config.overlay == "always" or (self.config.overlay == "background" and not self.window_in_front())

    def clear(self) -> None:
        self.active = self.heard_pending = False
        self.overlay.dismiss()

    def on_event(self, name: str, data: dict) -> None:
        o = self.overlay
        if name == "level" and o.state == "listening":
            o.mic_level(data["level"])
        elif name == "speech_level" and o.state == "speaking":
            QTimer.singleShot(int(data["delay"] * 1000), lambda: o.level(data["level"] * 1.3))  # when it is heard
        elif name == "voice_state":
            self._voice_state(data["state"])
        elif name == "message":
            if data["role"] == "user":
                self.heard_pending = data["source"] == "voice" or self.heard_pending
            elif self.active and data["source"] == "molly":
                o.set_text(reply=data["text"])
        elif name == "busy" and data["overlay"]:
            self._busy(data)
        elif name == "reply_delta" and self.active:
            o.set_text(reply=o.reply_text + data["text"])
        elif name == "reply_reset" and self.active:
            o.set_text(reply="")
        elif name == "speech":
            self._speech(data)
        elif name == "notice" and self._wanted() and not self.window_in_front():
            o.notice(data["text"])
        elif name == "stopped" and data["stopped"]:
            self.clear()

    def _voice_state(self, state: str) -> None:
        if state == "listening" and self._wanted():
            self.active = self.heard_pending = False
            self.overlay.listening()
        elif state == "transcribing" and self._wanted():
            self.overlay.thinking()
        elif state == "idle" and not self.active and not self.heard_pending \
                and self.overlay.state in ("listening", "thinking"):
            self.overlay.dismiss()

    def _busy(self, data: dict) -> None:
        o = self.overlay
        if data["busy"]:
            self.heard_pending, self.active = False, self._wanted()
            if self.active:
                o.set_text(heard=data["heard"], reply="")
                o.thinking()
            return
        if not self.active:
            return
        self.active = False
        if data["cancelled"]:
            if o.state in ("thinking", "speaking"):
                o.dismiss()
        elif not data["speaks"]:
            o.reply()
        elif self.speech == "idle":
            o.done()

    def _speech(self, data: dict) -> None:
        o, before = self.overlay, self.speech
        self.speech = data["state"]
        if self.speech == "playing" and data.get("caption") and self._wanted() and o.state != "listening":
            o.speaking(data["caption"])
        elif self.speech == "idle" and before != "idle":
            # A moment's grace: Alt pressed mid-reply ends speech just before listening begins.
            QTimer.singleShot(90, self._spoken)

    def _spoken(self) -> None:
        if self.speech == "idle" and self.overlay.state == "speaking":
            self.overlay.thinking() if self.active else self.overlay.done()
