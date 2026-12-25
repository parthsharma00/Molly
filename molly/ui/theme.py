"""Colours and stylesheet. Follows the Windows light or dark setting."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication

LIGHT = dict(bg="#ffffff", side="#f1f4f2", raised="#ffffff", line="#d5dcd8", text="#17211c", dim="#56635c",
             accent="#1f6b4f", on_accent="#ffffff", tint="#e0eee7", hover="#e6ebe8",
             danger="#b3261e", danger_tint="#fbe9e7", on_danger="#ffffff")
DARK = dict(bg="#161a18", side="#101312", raised="#1f2522", line="#36403b", text="#e8eeea", dim="#9fada6",
            accent="#7fd1ae", on_accent="#0d2219", tint="#24392f", hover="#252c29",
            danger="#f2857b", danger_tint="#3b2220", on_danger="#2a0906")

QSS = """
* {{ color: {text}; }}
QMainWindow, QDialog, #page {{ background: {bg}; }}
#side {{ background: {side}; border-right: 1px solid {line}; }}
#brand {{ font-size: 21px; font-weight: 600; }}
#title {{ font-size: 23px; font-weight: 600; }}
#section {{ font-size: 14px; font-weight: 600; }}
#dim {{ color: {dim}; }}
#overdue {{ color: {danger}; }}
QToolTip {{ background: {raised}; color: {text}; border: 1px solid {line}; padding: 4px; }}
QPushButton {{ background: {raised}; border: 1px solid {line}; border-radius: 7px; padding: 7px 14px; }}
QPushButton:hover {{ background: {hover}; }}
QPushButton:focus {{ border: 2px solid {accent}; padding: 6px 13px; }}
QPushButton:disabled {{ color: {dim}; }}
QPushButton#primary {{ background: {accent}; color: {on_accent}; border-color: {accent}; font-weight: 600; }}
QPushButton#primary:focus {{ border-color: {text}; }}
QPushButton#primary:disabled {{ background: {hover}; color: {dim}; border-color: {line}; }}
QPushButton#nav {{ background: transparent; border: 2px solid transparent; text-align: left; padding: 8px 12px; }}
QPushButton#nav:hover {{ background: {hover}; }}
QPushButton#nav:checked {{ background: {tint}; color: {accent}; font-weight: 600; }}
QPushButton#nav:focus {{ border-color: {accent}; }}
QPushButton#seg:checked {{ background: {tint}; color: {accent}; border-color: {accent}; }}
QPushButton#stop {{ background: {danger}; color: {on_danger}; border-color: {danger}; font-weight: 600; padding: 10px; }}
QPushButton#stop:focus {{ border-color: {text}; padding: 9px; }}
QPushButton#quiet {{ background: transparent; border-color: transparent; color: {dim}; padding: 5px 9px; }}
QPushButton#quiet:hover {{ background: {hover}; color: {text}; }}
QPushButton#quiet:focus {{ border-color: {accent}; padding: 4px 8px; }}
QLineEdit, QPlainTextEdit, QComboBox {{ background: {raised}; border: 1px solid {line}; border-radius: 7px;
  padding: 7px 10px; selection-background-color: {accent}; selection-color: {on_accent}; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{ border-color: {accent}; }}
QComboBox QAbstractItemView {{ background: {raised}; selection-background-color: {tint}; selection-color: {text}; }}
QScrollArea, QScrollArea > QWidget > QWidget#list {{ background: transparent; border: none; }}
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
#mine {{ background: {tint}; border-radius: 11px; padding: 9px 13px; }}
#hers {{ padding: 4px 2px; }}
#reminder {{ background: {raised}; border: 1px solid {accent}; border-radius: 11px; padding: 9px 13px; }}
#row {{ border-bottom: 1px solid {line}; }}
#banner {{ background: {danger_tint}; border-bottom: 1px solid {danger}; }}
#voicebar {{ background: {tint}; border-radius: 7px; }}
#notice {{ background: {raised}; border: 1px solid {line}; border-radius: 7px; padding: 8px 12px; }}
QListWidget, QTreeWidget {{ background: {bg}; border: none; outline: none; alternate-background-color: {side}; }}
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
    p.setBrush(QColor(LIGHT["accent"]))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(2, 2, 60, 60, 17, 17)
    font = QFont("Segoe UI")
    font.setPixelSize(40)
    font.setWeight(QFont.Weight.DemiBold)
    p.setFont(font)
    p.setPen(QColor("white"))
    p.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "M")
    dot = {"listening": "#e5484d", "processing": "#f5a524", "speaking": "#5eead4", "paused": "#9aa5a0"}.get(state)
    if dot:
        p.setPen(QPen(QColor("white"), 4))
        p.setBrush(QColor(dot))
        p.drawEllipse(36, 36, 25, 25)
    p.end()
    return QIcon(pixmap)
