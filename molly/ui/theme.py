"""Colours and stylesheet. Follows the Windows light or dark setting."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication

# Gemini's colours. Blue is Molly, rose is you, and violet is where the two meet.
FLOW = ("#4285f4", "#9b72cb", "#d96570")
LIGHT = dict(bg="#ffffff", side="#f0f4f9", raised="#f6f8fc", line="#d5dce6", edge="#747775", text="#1f1f1f", dim="#50545a",
             accent="#0b57d0", on_accent="#ffffff", tint="#d3e3fd", hover="#e3e9f2", you_tint="#fae4ec",
             danger="#b3261e", danger_tint="#f9dedc", on_danger="#ffffff")
DARK = dict(bg="#131314", side="#1b1c1d", raised="#1e1f20", line="#37393b", edge="#8e918f", text="#e3e3e3", dim="#b4b8bc",
            accent="#a8c7fa", on_accent="#062e6f", tint="#1f3760", hover="#2a2b2d", you_tint="#432c39",
            danger="#f2b8b5", danger_tint="#472523", on_danger="#601410")

QSS = """
* {{ color: {text}; }}
QMainWindow, QDialog, #page {{ background: {bg}; }}
#side {{ background: {side}; }}
#brand {{ font-family: "Segoe UI Variable Display"; font-size: 25px; font-weight: 700; }}
#title {{ font-family: "Segoe UI Variable Display"; font-size: 30px; font-weight: 700; }}
#hello {{ font-family: "Segoe UI Variable Display"; font-size: 36px; font-weight: 700; }}
#section {{ font-size: 16px; font-weight: 600; }}
#group {{ color: {dim}; font-size: 12px; }}
#dim {{ color: {dim}; }}
#overdue {{ color: {danger}; }}
QToolTip {{ background: {raised}; color: {text}; border: 1px solid {line}; padding: 4px; }}
QPushButton {{ background: {raised}; border: 1px solid {line}; border-radius: 10px; padding: 7px 15px; }}
QPushButton:hover {{ background: {hover}; }}
QPushButton:focus {{ border: 2px solid {accent}; padding: 6px 14px; }}
QPushButton:pressed {{ background: {tint}; }}
QPushButton:disabled {{ color: {dim}; }}
QPushButton#primary {{ background: {accent}; color: {on_accent}; border-color: {accent}; font-weight: 600; }}
QPushButton#primary:focus {{ border-color: {text}; }}
QPushButton#primary:disabled {{ background: {hover}; color: {dim}; border-color: {line}; }}
QPushButton#nav {{ background: transparent; border: 2px solid transparent; text-align: left; padding: 6px 10px; }}
QPushButton#nav:hover:!checked {{ background: {hover}; }}
QPushButton#nav:checked {{ color: {accent}; font-weight: 600; }}
#glow {{ background: {tint}; border-radius: 10px; }}
QPushButton#example {{ background: {raised}; border: 1px solid {line}; border-radius: 14px; text-align: left; padding: 13px 16px; }}
QPushButton#example:hover {{ background: {tint}; border-color: {accent}; }}
QPushButton#example:focus {{ border: 2px solid {accent}; padding: 12px 15px; }}
QPushButton#nav:focus {{ border-color: {accent}; }}
QPushButton#seg:checked {{ background: {tint}; color: {accent}; border-color: {accent}; }}
QPushButton#stop {{ background: transparent; color: {danger}; border-color: {danger}; font-weight: 600; padding: 9px; }}
QPushButton#stop:hover {{ background: {danger_tint}; }}
QPushButton#stop[busy="true"] {{ background: {danger}; color: {on_danger}; }}
QPushButton#stop:focus {{ border-color: {text}; padding: 8px; }}
QPushButton#quiet {{ background: transparent; border-color: transparent; color: {dim}; padding: 5px 9px; }}
QPushButton#quiet:hover {{ background: {hover}; color: {text}; }}
QPushButton#quiet:focus {{ border-color: {accent}; padding: 4px 8px; }}
QLineEdit, QPlainTextEdit, QComboBox {{ background: {raised}; border: 1px solid {edge}; border-radius: 10px;
  padding: 7px 10px; selection-background-color: {accent}; selection-color: {on_accent}; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{ border-color: {accent}; }}
QComboBox QAbstractItemView {{ background: {raised}; selection-background-color: {tint}; selection-color: {text}; }}
QScrollArea, #start > QWidget, #start > QWidget > QWidget, QScrollArea > QWidget > QWidget#list {{ background: transparent; border: none; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {dim}; border-radius: 4px; background: {raised}; }}
QCheckBox::indicator:hover, QCheckBox::indicator:focus {{ border: 1px solid {accent}; background: {tint}; }}
QCheckBox::indicator:checked {{ background: {accent}; border-color: {accent}; image: url("{check}"); }}
QTabWidget::pane {{ border: 1px solid {line}; border-radius: 7px; }}
QTabBar::tab {{ background: transparent; color: {dim}; padding: 8px 14px; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {accent}; border-bottom: 2px solid {accent}; font-weight: 600; }}
QTabBar::tab:focus {{ color: {text}; }}
QMenu {{ background: {raised}; border: 1px solid {line}; padding: 4px; }}
QMenu::item {{ padding: 6px 26px; }}
QMenu::item:selected {{ background: {tint}; }}
QMenu::item:disabled {{ color: {dim}; }}
QScrollBar:vertical {{ background: transparent; width: 11px; }}
QScrollBar::handle:vertical {{ background: {line}; border-radius: 4px; min-height: 30px; margin: 2px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}
#mine {{ background: {you_tint}; border-radius: 16px; border-bottom-right-radius: 4px; padding: 10px 15px; }}
#hers {{ padding: 4px 2px; }}
#reminder {{ background: {raised}; border: 1px solid {accent}; border-radius: 16px; padding: 10px 15px; }}
#row {{ background: {raised}; border-radius: 12px; }}
#banner {{ background: {danger_tint}; border-bottom: 1px solid {danger}; }}
#voicebar {{ background: {you_tint}; border-radius: 12px; }}
#notice {{ background: {raised}; border: 1px solid {line}; border-radius: 12px; padding: 8px 12px; }}
QListWidget, QTreeWidget {{ background: transparent; border: none; outline: none; alternate-background-color: {side}; }}
QListWidget::item {{ padding: 9px 6px; border-bottom: 1px solid {line}; }}
QListWidget::item:selected, QTreeWidget::item:selected {{ background: {tint}; color: {text}; }}
QTreeWidget::item {{ padding: 6px 4px; }}
QHeaderView::section {{ background: {bg}; color: {dim}; border: none; border-bottom: 1px solid {line}; padding: 6px 4px; }}
QProgressBar {{ background: {hover}; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }}
QProgressBar::chunk {{ background: {accent}; border-radius: 3px; }}
"""


def colors(app: QApplication) -> dict[str, str]:
    return DARK if app.styleHints().colorScheme() == Qt.ColorScheme.Dark else LIGHT


def apply(app: QApplication) -> None:
    app.setStyle("Fusion")
    c, palette, role = colors(app), QPalette(), QPalette.ColorRole
    for part, name in {role.Window: "bg", role.Base: "raised", role.AlternateBase: "side", role.Button: "raised",
                       role.Text: "text", role.WindowText: "text", role.ButtonText: "text",
                       role.PlaceholderText: "dim", role.Highlight: "accent", role.HighlightedText: "on_accent",
                       role.Accent: "accent", role.Link: "accent"}.items():
        palette.setColor(part, QColor(c[name]))
    app.setPalette(palette)
    font = QFont("Segoe UI Variable Text")
    font.setPointSizeF(10.5)
    app.setFont(font)
    app.setStyleSheet(QSS.format(**c, check=(Path(__file__).parent / f"check-{'dark' if c is DARK else 'light'}.svg").as_posix()))


def icon(state: str = "ready") -> QIcon:
    """The app icon, with a coloured dot in the tray while Molly is doing something."""
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint = QLinearGradient(2, 2, 62, 62)
    for i, colour in enumerate(FLOW):
        paint.setColorAt(i / 2, QColor(colour))
    p.setBrush(paint)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(2, 2, 60, 60, 17, 17)
    font = QFont("Segoe UI")
    font.setPixelSize(40)
    font.setWeight(QFont.Weight.DemiBold)
    p.setFont(font)
    p.setPen(QColor("white"))
    p.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "M")
    dot = {"listening": "#d96570", "processing": "#9b72cb", "speaking": "#4285f4", "paused": "#9aa5a0"}.get(state)
    if dot:
        p.setPen(QPen(QColor("white"), 4))
        p.setBrush(QColor(dot))
        p.drawEllipse(36, 36, 25, 25)
    p.end()
    return QIcon(pixmap)
