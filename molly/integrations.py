"""Outside services, and what each can really do right now.

Every service has one of four states. Replies about what Molly can do, and the list the
language model is given, are both built from them, so neither can drift from the truth.
The plug-in shape comes from Synergy's agents, with one firm difference: a service that
isn't connected offers no tools and says so.

To add one: subclass Integration, return Tool objects from tools(), and add it in
build(). Its tools then reach the model, the stop control, the approval rule and the
activity log. Tasks it creates should set source, source_ref (the item's id or URL) and
source_time.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .names import BY_ID
from .router import Route
from .store import Store
from .tools import Tool


class State(str, Enum):
    AVAILABLE = "available"
    NOT_CONFIGURED = "not configured"
    UNAVAILABLE = "temporarily unavailable"
    NOT_IMPLEMENTED = "not built yet"


@dataclass
class Status:
    state: State
    detail: str = ""  # a full sentence: why, or what works


class Integration:
    id = ""
    can = ""  # completes "I can ..." once it is available
    connect = ""  # what the user does to turn it on
    private = False  # what it returns is kept out of the prompt once the conversation has moved on

    @property
    def label(self) -> str:
        return BY_ID[self.id].label

    def match(self, text: str, named: bool) -> Route | None:
        """Something certain to do for this request, without the model. named: the user said this service's name."""
        return None

    def about(self, text: str) -> bool:
        """True if text is about this service without naming it, so that its tools are offered to the model."""
        return False

    def status(self) -> Status:
        return Status(State.NOT_IMPLEMENTED)

    def tools(self) -> list[Tool]:
        return []


class Planned(Integration):
    """Named so that Molly can be honest about it. It has no code behind it."""

    def __init__(self, id: str, can: str):
        self.id, self.can = id, can


class WhatsAppChats(Integration):
    id = "whatsapp"
    can = "search WhatsApp chats and voice notes you have imported"
    connect = "Import an exported chat on the Chats page."

    def __init__(self, store: Store):
        self.store = store

    def status(self) -> Status:
        chats = self.store.query("SELECT COUNT(*) n FROM wa_chat WHERE source='whatsapp'")[0]["n"]
        if not chats:
            return Status(State.NOT_CONFIGURED, "No chats have been imported yet.")
        return Status(State.AVAILABLE, f"{chats} imported chat{'s' if chats != 1 else ''}. I can't see live messages or send any.")


class Registry:
    def __init__(self, integrations: list[Integration]):
        self.all = {i.id: i for i in integrations}

    def get(self, app_id: str | None) -> Integration | None:
        return self.all.get("claude_code" if app_id == "claude" else app_id or "")

    def match(self, text: str, app: str | None) -> tuple[str, Route] | None:
        """The service named, or else the first available one that is certain what text asks for."""
        named = self.get(app)
        for i in [named] if named else self.all.values():
            if (named or i.status().state is State.AVAILABLE) and (route := i.match(text, bool(named))):
                return i.id, route
        return None

    def topic(self, text: str) -> str | None:
        return next((i.id for i in self.all.values() if i.about(text)), None)

    def private(self) -> set[str]:
        return {i.id for i in self.all.values() if i.private}

    def tools(self) -> list[Tool]:
        """Every tool of every service. Each one is only offered while its service is available."""
        found = []
        for i in self.all.values():
            for tool in i.tools():
                tool.topic = i.id
                tool.ready = lambda i=i: i.status().state is State.AVAILABLE
                found.append(tool)
        return found

    def explain(self, app_id: str, again: str = "") -> str:
        """What the user is told about a service. again: "clarification" or "correction" when they are putting a name right."""
        i = self.get(app_id)
        if i is None:
            return "I don't have a connection for that."
        status, detail = i.status(), ""
        detail = f" {status.detail}" if status.detail else ""
        if status.state is State.AVAILABLE:
            return f"{i.label} is connected. I can {i.can}.{detail}"
        if status.state is State.NOT_CONFIGURED:
            if again:
                return f"{'Got it' if again == 'correction' else 'Yes'}, {i.label}. It isn't connected yet.{detail} {i.connect}"
            return f"I can {i.can} once it's turned on, but it isn't connected yet.{detail} {i.connect}"
        if status.state is State.UNAVAILABLE:
            return f"{i.label} is set up, but I can't reach it right now.{detail}"
        if again:
            return f"{'Got it' if again == 'correction' else 'Yes'}, {i.label}. That connection hasn't been built yet.{detail}"
        return f"My {i.label} connection hasn't been built yet, so I can't {i.can}.{detail}"

    def lines(self) -> str:
        """For the language model."""
        return "\n".join(f"- {i.label}: {s.state.value}. {'You can' if s.state is State.AVAILABLE else 'It would let you'} "
                         f"{i.can}.{' ' + s.detail if s.detail else ''}" for i in self.all.values() for s in [i.status()])


def planned() -> list[Integration]:
    return [
        Planned("edimension", "check eDimension for assignments and announcements"),
        Planned("myportal", "check MyPortal for notices and schedules"),
        Planned("email", "read your email"),
        Planned("calendar", "read or change your calendar"),
        Planned("telegram", "read or send Telegram messages"),
    ]
