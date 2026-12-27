"""Learning Molly: the Guide page, and what an empty chat shows."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ..assistant import Assistant
from ..integrations import State
from ..voice.hotkey import talk_key
from .connect import Row
from .pages import Page, ScrollList, button, label
from .presence import Hello, Presence

EXAMPLES = [("See your day", "what's on today"), ("Add a task", "add task finish lab report by Friday 5pm"),
            ("Set a reminder", "remind me to call mum tomorrow at 7pm"), ("Ask anything", "explain bending moments in simple words")]

SAY = [
    ("Your day and tasks", ["what's on today", "add task finish lab report by Friday 5pm", "mark lab report as done", "list my tasks"]),
    ("Reminders", ["remind me to call mum tomorrow at 7pm", "remind me every weekday at 9am to check email", "list reminders"]),
    ("Things to remember", ["remember that my studio group meets on Tuesdays", "what do you remember"]),
    ("School, once connected", ["what's due this week", "did any deadlines change", "what should I work on"]),
    ("Business, once connected", ["how are my ads doing"]),
]


def greeting(now: datetime) -> str:
    return "Good morning" if 4 <= now.hour < 12 else "Good afternoon" if 12 <= now.hour < 18 else "Good evening"


class Start(QWidget):
    """What an empty chat shows: Molly, listening, and four things to try."""
    chosen = Signal(str)
    guide = Signal()

    def __init__(self, assistant: Assistant):
        super().__init__()
        self.config = assistant.config
        self.presence = Presence(self.config, 150)
        self.hello, self.how = Hello(objectName="hello"), label("", "dim", wrap=True)
        grid = QGridLayout()
        grid.setSpacing(10)
        for i, (title, text) in enumerate(EXAMPLES):
            card = QPushButton(f"{title}\n“{text}”", objectName="example")
            card.clicked.connect(lambda _=False, text=text: self.chosen.emit(text))
            grid.addWidget(card, i // 2, i % 2)
        row = QHBoxLayout()
        row.addWidget(button("New to Molly? Open the guide", self.guide.emit, "quiet"))
        row.addStretch()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        for part in (self.presence, self.hello, self.how):
            box.addWidget(part)
        box.addSpacing(10)
        box.addLayout(grid)
        box.addLayout(row)
        box.addStretch()
        self.refresh()

    def refresh(self) -> None:
        self.hello.setText(f"{greeting(datetime.now())}. What do you need?")
        self.how.setText((f"Hold {talk_key(self.config)[0]} and speak, or type below. " if self.config.push_to_talk else "Type below. ")
                         + "Pick an example to put it in the box, then change it or press Enter.")


class GuidePage(Page):
    def __init__(self, assistant: Assistant, try_it: Callable[[str], Any], open_page: Callable[[str], Any],
                 open_settings: Callable[[str], Any], phones: Callable[[], int]):
        super().__init__(assistant)
        self.try_it, self.open_page, self.open_settings, self.phones = try_it, open_page, open_settings, phones
        self.box.addWidget(label("Guide", "title"))
        self.box.addWidget(label("Molly keeps your tasks, reminders and notes, answers questions, and tells you what's coming up. "
                                 "You talk to her in ordinary sentences.", "dim", wrap=True))
        self.list = ScrollList(6)
        self.box.addWidget(self.list, 1)

    def _heading(self, text: str, about: str = "") -> None:
        title = label(text, "section")
        title.setContentsMargins(0, 16, 0, 2)
        self.list.add(title)
        if about:
            self.list.add(label(about, "dim", wrap=True))

    def refresh(self) -> None:
        config, bar = self.assistant.config, self.list.verticalScrollBar()
        place = bar.value()
        self.list.clear()
        self._heading("Three ways to reach her")
        key, _ = talk_key(config)
        if config.push_to_talk:
            self.list.add(Row(f"Hold {key} and speak", [("Works in any app. Let go when you've finished. The microphone is off the rest of the time.", "dim")],
                              [button("Test my microphone", lambda: self.open_settings("microphone"))]))
        if config.command_key:
            self.list.add(Row(f"Press {config.command_key}", [("Opens a small box over any app. Type, then press Enter.", "dim")]))
        self.list.add(Row("Type in Chat", [("Best for longer questions.", "dim")], [button("Open Chat", lambda: self.open_page("Chat"))]))

        self._heading("Things to say", "Press Try to put one in the chat box. Nothing is sent until you press Enter.")
        for title, phrases in SAY:
            group = label(title, "dim")
            group.setContentsMargins(0, 8, 0, 0)
            self.list.add(group)
            for phrase in phrases:
                self.list.add(Row(f"“{phrase}”", [], [button("Try", lambda p=phrase: self.try_it(p))]))

        self._heading("Set up when you're ready", "All of this is optional. Molly works without any of it.")
        services = self.assistant.services.all

        def on(*ids: str) -> bool:
            return any(services[i].status().state is State.AVAILABLE for i in ids if i in services)
        steps = [("Your phone", "Phone", bool(self.phones()), "Tasks, reminders and chats stay the same on both devices."),
                 ("School", "School", bool(self.assistant.school.connected()), "Deadlines and events from eDimension, your calendar and your email."),
                 ("Business", "Business", on("meta_ads", "spreadsheet"), "Ad results and sales, with your approval before any spending changes."),
                 ("Claude Code", "Claude", config.claude_history or config.claude_work, "Hand coding work to Claude and hear when it's done.")]
        for title, page, done, about in steps:
            self.list.add(Row(title, [(("Connected. " if done else "") + about, "dim")],
                              [button("Open" if done else "Set up", lambda page=page: self.open_page(page))]))

        self._heading("Good to know")
        for title, about in [
            ("Closing the window doesn't quit", "Molly stays near the clock so reminders still arrive. Right-click her icon there to quit."),
            ("Stop halts everything", "Ctrl+. or the Stop button ends what she's doing. She waits until you press Resume."),
            ("She asks before anything that matters", "Changes to ad spending wait on the Today page until you approve them."),
            ("The ribbon shows what she's doing", "Rose means she's hearing you, blue means she's speaking, all the colours moving fast mean she's thinking, and a flat grey line means she's paused."),
        ]:
            self.list.add(Row(title, [(about, "dim")]))
        bar.setValue(place)
