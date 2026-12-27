"""Molly's ribbon, and the few movements the window uses.

The ribbon shows what Molly is doing: rose while she hears you, blue while she speaks, every
colour in quick movement while she thinks, and a flat grey line while she is paused.
"""
from __future__ import annotations

import math
import time
from typing import Any, Callable

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPointF, QRect, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QGraphicsOpacityEffect, QLabel, QPushButton, QStackedWidget, QWidget

from . import theme
from .overlay import animations_on

# How high the ribbon swings at rest, how fast it flows, how much is your colour, and how much colour there is.
LOOKS = {"ready": (0.34, 0.45, 0.5, 1.0), "listening": (0.28, 1.5, 1.0, 1.0), "processing": (0.46, 2.6, 0.5, 1.0),
         "speaking": (0.36, 1.5, 0.0, 1.0), "paused": (0.03, 0.0, 0.0, 0.0)}


def blend(a: QColor, b: QColor, t: float) -> QColor:
    return QColor.fromRgbF(*(x + (y - x) * t for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])))


def flow(t: float) -> QColor:
    """Blue at 0, violet halfway, rose at 1."""
    blue, violet, rose = (QColor(c) for c in theme.FLOW)
    return blend(blue, violet, t * 2) if t < 0.5 else blend(violet, rose, t * 2 - 1)


class Hello(QLabel):
    """A greeting written in the ribbon's colours."""

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        paint = QLinearGradient(0, 0, self.fontMetrics().horizontalAdvance(self.text()), 0)
        for i, colour in enumerate(theme.FLOW):
            paint.setColorAt(i / 2, QColor(colour))
        p.setPen(QPen(paint, 1))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap, self.text())


class Presence(QWidget):
    def __init__(self, config, height: int):
        super().__init__()
        self.config, self.state = config, "ready"
        self._now, self._phase, self._last = list(LOOKS["ready"]), 0.0, 0.0
        self._loud = self._target = 0.0
        self.setFixedHeight(height)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._frame = QTimer(self, interval=33)
        self._frame.timeout.connect(self._tick)

    def set_state(self, state: str) -> None:
        self.state = state
        self.setAccessibleName(f"Molly is {state}")
        self._target = 0.0
        self._wake()

    def set_level(self, level: float) -> None:
        self._target = max(self._target, min(1.0, level))

    def _wake(self) -> None:
        if not animations_on(self.config):
            self._now = list(LOOKS[self.state])
            self._frame.stop()
            self.update()
        elif self.isVisible() and not self._frame.isActive():
            self._last = time.monotonic()
            self._frame.start()

    def _tick(self) -> None:
        now = time.monotonic()
        passed, self._last = min(now - self._last, 0.1), now
        look = LOOKS[self.state]
        self._now = [a + (b - a) * min(1.0, passed * 5) for a, b in zip(self._now, look)]
        self._loud += (self._target - self._loud) * min(1.0, passed * 14)
        self._target *= 0.86
        self._phase += passed * self._now[1]
        self.update()
        settled = all(abs(a - b) < 0.01 for a, b in zip(self._now, look))
        # At rest it only moves while someone can see it, so an idle Molly costs nothing.
        if settled and (self.state == "paused" or (self.state == "ready" and not self.window().isActiveWindow())):
            self._frame.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.window().installEventFilter(self)
        self._wake()

    def hideEvent(self, event) -> None:
        self._frame.stop()
        super().hideEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if event.type() == event.Type.WindowActivate:
            self._wake()
        return False

    def paintEvent(self, event) -> None:
        swing, _, yours, colour = self._now
        grey = QColor(theme.colors(QApplication.instance())["dim"])
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        width, middle = self.width(), self.height() / 2
        reach = middle * min(1.0, swing + self._loud * 0.7) * 0.94
        steps = max(24, width // 7)
        for i, (waves, speed, offset, alpha) in enumerate(((1.5, 1.0, 0.0, 0.38), (2.1, -0.8, 1.9, 0.52), (1.2, 1.35, 4.0, 0.76))):
            top, bottom = [], []
            for n in range(steps + 1):
                t = n / steps
                fade = math.sin(math.pi * t) ** 1.5  # thin at both ends
                turn = waves * math.tau * t + offset + self._phase * speed
                thick = (0.9 + middle * (0.10 + 0.16 * swing) * (1 + math.sin(turn * 0.7 + i))) * fade
                y = middle + math.sin(turn) * reach * fade
                top.append(QPointF(t * width, y - thick))
                bottom.append(QPointF(t * width, y + thick))
            path = QPainterPath(top[0])
            for point in top[1:] + bottom[::-1]:
                path.lineTo(point)
            path.closeSubpath()
            # It runs from her colour to yours, unless one of you is speaking.
            lean = 0.5 * (1 - abs(yours - 0.5) * 1.6)
            paint = QLinearGradient(0, 0, width, 0)
            for at, share in ((0.1, yours - lean), (0.5, yours), (0.9, yours + lean)):
                tone = blend(grey, flow(min(1.0, max(0.0, share))), colour)
                tone.setAlphaF(alpha)
                paint.setColorAt(at, tone)
            p.setBrush(paint)
            p.drawPath(path)


# Movements. Each one ends in the ordinary layout, so nothing depends on it running.
def run(owner: QWidget, ms: int, step: Callable[[float], Any], end: Callable[[], Any] | None = None,
        curve: QEasingCurve.Type = QEasingCurve.Type.OutCubic) -> QVariantAnimation:
    move = QVariantAnimation(owner, startValue=0.0, endValue=1.0, duration=ms, easingCurve=curve)
    move.valueChanged.connect(step)
    if end:
        move.finished.connect(end)
    move.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
    return move


def appear(widget: QWidget, config) -> None:
    """Fade a new message in as it rises the last few pixels."""
    if not animations_on(config):
        return
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    margins = widget.layout().contentsMargins()

    def step(t: float) -> None:
        effect.setOpacity(t)
        widget.layout().setContentsMargins(margins.left(), margins.top() + round(10 * (1 - t)), margins.right(), margins.bottom())
    run(widget, 240, step, lambda: widget.setGraphicsEffect(None))


def fold(widget: QWidget, config, end: Callable[[], Any]) -> None:
    """Close the gap a finished row leaves, then call `end`."""
    if not animations_on(config) or not widget.isVisible():
        QTimer.singleShot(0, end)
        return
    effect, height = QGraphicsOpacityEffect(widget), widget.height()
    widget.setGraphicsEffect(effect)

    def step(t: float) -> None:
        effect.setOpacity(max(0.0, 1 - t * 1.6))
        widget.setFixedHeight(max(0, round(height * (1 - t))))
    QTimer.singleShot(160, widget, lambda: run(widget, 220, step, end, QEasingCurve.Type.InOutCubic))  # long enough to see the tick


class Pages(QStackedWidget):
    """Pages that change with a short lift: a picture of the old page rises and fades above the new one."""

    def __init__(self, config):
        super().__init__()
        self.config = config
        self._old = QLabel(self)
        self._old.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._old.hide()
        self._move: QVariantAnimation | None = None

    def show_page(self, page: QWidget) -> None:
        if page is self.currentWidget():
            return
        picture = self.grab() if self.isVisible() and animations_on(self.config) else None
        self.setCurrentWidget(page)
        if picture is None:
            return
        if self._move:
            self._move.stop()
        effect = QGraphicsOpacityEffect(self._old)
        self._old.setGraphicsEffect(effect)
        self._old.setPixmap(picture)
        self._old.setGeometry(self.rect())
        self._old.show()
        self._old.raise_()

        def step(t: float) -> None:
            effect.setOpacity(max(0.0, 1 - t * 1.5))  # gone early, so two pages are never readable at once
            self._old.move(0, round(-14 * t))

        def end() -> None:
            self._old.hide()
            self._move = None
        self._move = run(self, 190, step, end)


class NavGlow(QWidget):
    """The highlight behind the chosen page's name. It slides to the next one."""

    def __init__(self, parent: QWidget, config):
        super().__init__(parent)
        self.config, self._target, self._move = config, None, None
        self.setObjectName("glow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.lower()

    def follow(self, target: QPushButton) -> None:
        if self._target:
            self._target.removeEventFilter(self)
        old, self._target = self._target, target
        target.installEventFilter(self)
        if self._move:
            self._move.stop()
            self._move = None
        start, end = QRect(self.geometry()), target.geometry()
        if old is None or not self.isVisible() or not animations_on(self.config):
            self.setGeometry(end)
            return

        def step(t: float) -> None:
            self.setGeometry(QRect(end.x(), round(start.y() + (end.y() - start.y()) * t), end.width(), end.height()))

        def done() -> None:
            self._move = None
        self._move = run(self, 230, step, done)

    def eventFilter(self, watched, event) -> bool:
        if watched is self._target and event.type() in (event.Type.Move, event.Type.Resize) and not self._move:
            self.setGeometry(watched.geometry())
        return False


# Icons, drawn from the same shapes as the phone app
SHAPES = {
    "Chat": "M20,2H4c-1.1,0 -2,0.9 -2,2v18l4,-4h14c1.1,0 2,-0.9 2,-2V4C22,2.9 21.1,2 20,2z",
    "Today": "M19,3h-1V1h-2v2H8V1H6v2H5C3.89,3 3,3.9 3,5v14c0,1.1 0.89,2 2,2h14c1.1,0 2,-0.9 2,-2V5C21,3.9 20.1,3 19,3zM19,19H5V8h14V19zM7,10h5v5H7z",
    "Tasks": "M9,16.17L4.83,12l-1.42,1.41L9,19 21,7l-1.41,-1.41z",
    "Memory": "M17,3H7c-1.1,0 -2,0.9 -2,2v16l7,-3 7,3V5c0,-1.1 -0.9,-2 -2,-2z",
    "School": "M5,13.18v4L12,21l7,-3.82v-4L12,17L5,13.18zM12,3L1,9l11,6 9,-4.91V17h2V9L12,3z",
    "Business": "M20,4H4v2h16V4zM21,14v-2l-1,-5H4l-1,5v2h1v6h10v-6h4v6h2v-6h1zM12,18H6v-4h6v4z",
    "Claude": "M9.4,16.6L4.8,12l4.6,-4.6L8,6l-6,6 6,6 1.4,-1.4zM14.6,16.6l4.6,-4.6 -4.6,-4.6L16,6l6,6 -6,6 -1.4,-1.4z",
    "Phone": "M17,1.01L7,1c-1.1,0 -2,0.9 -2,2v18c0,1.1 0.9,2 2,2h10c1.1,0 2,-0.9 2,-2V3c0,-1.1 -0.9,-1.99 -2,-1.99zM17,19H7V5h10v14z",
    "Chats": "M21,6h-2v9H6v2c0,0.55 0.45,1 1,1h11l4,4V7c0,-0.55 -0.45,-1 -1,-1zM17,12V3c0,-0.55 -0.45,-1 -1,-1H3c-0.55,0 -1,0.45 -1,1v14l4,-4h10c0.55,0 1,-0.45 1,-1z",
    "Personality": "M12,12c2.21,0 4,-1.79 4,-4s-1.79,-4 -4,-4 -4,1.79 -4,4 1.79,4 4,4zM12,14c-2.67,0 -8,1.34 -8,4v2h16v-2c0,-2.66 -5.33,-4 -8,-4z",
    "Activity": "M3,13h2v-2H3v2zM3,17h2v-2H3v2zM3,9h2V7H3v2zM7,13h14v-2H7v2zM7,17h14v-2H7v2zM7,7v2h14V7H7z",
    "Guide": "M11,18h2v-2h-2v2zM12,2C6.48,2 2,6.48 2,12s4.48,10 10,10 10,-4.48 10,-10S17.52,2 12,2zM12,20c-4.41,0 -8,-3.59 -8,-8s3.59,-8 8,-8 8,3.59 8,8 -3.59,8 -8,8z"
             "M12,6c-2.21,0 -4,1.79 -4,4h2c0,-1.1 0.9,-2 2,-2s2,0.9 2,2c0,2 -3,1.75 -3,5h2c0,-2.25 3,-2.5 3,-5 0,-2.21 -1.79,-4 -4,-4z",
    "Settings": "M3,17v2h6v-2H3zM3,5v2h10V5H3zM13,21v-2h8v-2h-8v-2h-2v6h2zM7,9v2H3v2h4v2h2V9H7zM21,13v-2H11v2h10zM15,9h2V7h4V5h-4V3h-2v6z",
}


def glyph(name: str) -> QIcon:
    """An icon in the current colours: quiet normally, the accent when its page is open."""
    c, icon = theme.colors(QApplication.instance()), QIcon()
    for colour, state in ((c["dim"], QIcon.State.Off), (c["accent"], QIcon.State.On)):
        picture = QPixmap()
        picture.loadFromData(f'<svg xmlns="http://www.w3.org/2000/svg" width="72" height="72" viewBox="0 0 24 24">'
                             f'<path fill="{colour}" fill-rule="evenodd" d="{SHAPES[name]}"/></svg>'.encode(), "SVG")
        for mode in (QIcon.Mode.Normal, QIcon.Mode.Active):
            icon.addPixmap(picture, mode, state)
    return icon
