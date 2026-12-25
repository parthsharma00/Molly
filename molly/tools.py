"""Things Molly can do, and the one gate every action passes through.

The command router and the language model both call tools by name via
Actions.run, which applies the stop control, the approval rule and the
activity log. Integrations add their own Tool objects to the same registry.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any, Callable

from .control import Stopped, StopControl, Token
from .store import Store, iso, now_iso, parse_iso
from .when import When, due_day, friendly, is_overdue, next_occurrence, parse_repeat, parse_when

log = logging.getLogger(__name__)
APPROVAL_LASTS = timedelta(hours=24)  # after that the figures behind a request may be out of date


class ToolError(Exception):
    """A problem worth telling the user (or the model) about in plain words."""


class Result(str):
    """A tool's message, plus the record it is about, so that "it" can be understood later."""
    entity: dict[str, str] | None = None  # kind, id, title
    items: list[dict[str, str]] = []  # what a numbered list showed, in order

    def __new__(cls, text: str, entity: dict[str, str] | None = None, items: list[dict[str, str]] | None = None):
        self = super().__new__(cls, text)
        self.entity, self.items = entity, items or []
        return self


def about(kind: str, row: dict[str, Any], title: str = "title") -> dict[str, str]:
    return {"kind": kind, "id": row["id"], "title": row[title]}


@dataclass
class Tool:
    name: str
    description: str
    run: Callable[..., str]  # called as run(source=..., **arguments)
    params: dict[str, str] = field(default_factory=dict)  # name -> description
    required: tuple[str, ...] = ()
    read_only: bool = False  # read-only tools are not written to the activity log
    needs_approval: bool = False  # for example, anything that changes ad spending
    preview: Callable[..., str] | None = None  # says exactly what approving would do, called with the same arguments
    offered: bool = True  # False for steps only the app itself takes, which the model never sees
    direct: bool = False  # its message is the answer, shown exactly as it is
    topic: str = ""  # the service it belongs to; the model only sees it when that is being discussed
    ready: Callable[[], bool] = lambda: True

    def schema(self) -> dict[str, Any]:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "required": list(self.required), "properties": {
                k: {"type": "string", "description": v} for k, v in self.params.items()}}}}


class Actions:
    def __init__(self, store: Store, control: StopControl, tools: list[Tool]):
        self.store, self.control = store, control
        self.tools = {t.name: t for t in tools}

    def add(self, tool: Tool) -> None:
        self.tools[tool.name] = tool

    def schemas(self, topics: set[str] | None = None) -> list[dict[str, Any]]:
        """Tools to offer the model: the everyday ones, plus those of the services being discussed."""
        return [t.schema() for t in self.tools.values()
                if t.offered and (not t.topic or topics is None or t.topic in topics) and t.ready()]

    def run(self, name: str, args: dict[str, Any], token: Token | None, source: str) -> tuple[bool, str]:
        """Returns (succeeded, message). Raises Stopped if stop was pressed first.

        token is None only for the user's own clicks in the app, which Stop does not block.
        """
        if token:
            token.check()
        tool = self.tools.get(name)
        if tool is None:
            return False, f"There is no tool called {name}."
        if not tool.ready():
            return False, "That service isn't connected right now."
        args = {k: str(v).strip() for k, v in args.items() if k in tool.params and v is not None}
        missing = [k for k in tool.required if not args.get(k)]
        if missing:
            return False, f"Missing: {', '.join(missing)}."
        if tool.needs_approval:
            try:
                summary = tool.preview(**args) if tool.preview else f"{tool.name} {args}"
            except ToolError as exc:
                return False, str(exc)
            self.ask_approval(name, args, summary)
            message = f"This needs your approval, so nothing has changed yet: {summary} You can approve or decline it on the Today page."
            self.store.log("action", message, args, "blocked")
            return False, message
        return self._run(tool, args, source)

    def _run(self, tool: Tool, args: dict[str, str], source: str) -> tuple[bool, str]:
        name = tool.name
        try:
            message = tool.run(source=source, **args)
        except Stopped:
            raise
        except ToolError as exc:
            return False, str(exc)
        except Exception as exc:
            log.exception("Tool %s failed", name)
            self.store.log("action", f"{name} failed: {exc}", args, "error")
            return False, f"That failed: {exc}"
        if not tool.read_only:
            self.store.log("action", message, {"tool": name, "source": source, **args})
        return True, message


    # Approval. An approved action runs once, with exactly the arguments the user saw.
    def ask_approval(self, tool: str, args: dict[str, str], summary: str) -> dict[str, Any]:
        with self.store.transaction():
            same = [a for a in self.pending() if a["tool"] == tool and json.loads(a["arguments"]) == args]
            if same:
                return same[0]
            row = {"id": str(uuid.uuid4()), "tool": tool, "arguments": json.dumps(args), "summary": summary, "created_at": now_iso(),
                   "expires_at": iso(datetime.now().astimezone() + APPROVAL_LASTS)}
            self.store.db.execute(f"INSERT INTO approval ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
            return row

    def pending(self) -> list[dict[str, Any]]:
        with self.store.transaction():
            self.store.db.execute("UPDATE approval SET status='expired' WHERE status='pending' AND expires_at<=?", (now_iso(),))
            return self.store.query("SELECT * FROM approval WHERE status='pending' ORDER BY created_at")

    def decide(self, id: str, approve: bool) -> tuple[bool, str]:
        """The user's own click. The model has no way to reach this."""
        with self.store.transaction():
            row = next((a for a in self.pending() if a["id"] == id), None)
            if row is None:
                return False, "That request has expired or was already decided. Nothing was done."
            self.store.db.execute("UPDATE approval SET status=?, decided_at=? WHERE id=?", ("running" if approve else "declined", now_iso(), id))
        if not approve:
            self.store.log("control", f"You declined: {row['summary']}")
            return True, "Declined. Nothing was changed."
        tool = self.tools.get(row["tool"])
        ok, message = self._run(tool, json.loads(row["arguments"]), "approved") if tool and tool.ready() else (False, "That service isn't connected any more.")
        with self.store.lock:
            self.store.db.execute("UPDATE approval SET status=?, result=? WHERE id=?", ("done" if ok else "failed", str(message), id))
        return ok, message


def today_view(store: Store) -> dict[str, list[dict[str, Any]]]:
    today = datetime.now().date()
    view: dict[str, list] = {"overdue": [], "today": [], "upcoming": [], "reminders": []}
    for task in store.tasks():
        if not task["due"]:
            continue
        if is_overdue(task["due"]):
            view["overdue"].append(task)
        elif due_day(task["due"]) == today:
            view["today"].append(task)
        elif due_day(task["due"]) <= today + timedelta(days=7):
            view["upcoming"].append(task)
    view["reminders"] = [r for r in store.reminders() if due_day(r["due_at"]) <= today]
    return view


def _strict_when(text: str) -> When:
    """For tool arguments: the whole phrase must be understood, not just part of it."""
    found = parse_when(text)
    leftover = re.sub(r"\b(on|at|by|the|due|of|this|coming)\b|\W", "", found.rest, flags=re.I) if found else text
    if found is None or leftover:
        raise ToolError(f"I could not understand the time '{text}'. Try something like "
                        "'tomorrow at 5pm', 'in 20 minutes', 'friday' or '3 January 14:00'.")
    return found


def users_time(when: str, text: str) -> str:
    """`when` as the model gave it, checked against what the user said in `text`.

    The model is told to copy the user's words. When it works out a date itself it is often wrong by a day or a week,
    so a date that matches nothing the user said is replaced by their own words, or refused if they gave several.
    """
    repeat, bare = parse_repeat(when)
    if repeat and not parse_repeat(text)[0]:  # it added "every day" by itself
        when = bare.strip()
    if when.lower() in text.lower():
        return when
    said, rest = [], parse_repeat(text)[1]
    for _ in range(5):
        if not (found := parse_when(rest)):
            break
        if not any(s.at == found.at for s in said):  # "Wednesday 30 December" names one day twice
            said.append(found)
        rest = found.rest
    given = parse_when(parse_repeat(when)[1])
    if not said or (given and any(given.at == s.at and given.has_time == s.has_time for s in said)):
        return when  # it matches, or the time was mentioned earlier in the conversation
    if len(said) > 1:
        raise ToolError(f"'{when}' doesn't match any of the times the user mentioned. Copy their exact words.")
    own = said[0].at.strftime("%Y-%m-%dT%H:%M" if said[0].has_time else "%Y-%m-%d")
    return f"{repeat} {own}" if repeat and parse_repeat(when)[0] else own


def _find(rows: list[dict], key: str, text: str, what: str) -> dict:
    """The one row matching text. Refuses to guess between several."""
    wanted = text.lower().strip(" .\"'")
    words = set(re.findall(r"\w+", wanted))
    for matches in (
        [r for r in rows if r["id"] == text],
        [r for r in rows if r[key].lower() == wanted],
        [r for r in rows if words and words <= set(re.findall(r"\w+", r[key].lower()))],
        [r for r in rows if difflib.SequenceMatcher(None, wanted, r[key].lower()).ratio() > 0.75],
    ):
        if len(matches) == 1:
            return matches[0]
        if matches:
            names = "; ".join(r[key] for r in matches[:5])
            raise ToolError(f"More than one {what} matches '{text}': {names}. Which one?")
    raise ToolError(f"I could not find a {what} matching '{text}'.")


def describe_task(task: dict) -> str:
    if not task["due"]:
        return task["title"]
    word = "was due" if is_overdue(task["due"]) else "due"
    return f"{task['title']} ({word} {friendly(task['due'])})"


def describe_reminder(reminder: dict) -> str:
    repeat = f", {reminder['repeat']}" if reminder["repeat"] else ""
    return f"{reminder['text']} ({friendly(reminder['due_at'])}{repeat})"


def _bullets(heading: str, items: list[str]) -> str:
    return heading + "\n" + "\n".join(f"- {i}" for i in items)


def local_tools(store: Store) -> list[Tool]:
    def add_task(source: str, title: str, when: str = "", notes: str = "") -> str:
        due = _strict_when(when).due if when else None
        task = store.create("task", title=title, notes=notes, due=due,
                            source=source, source_time=now_iso())
        return Result(f"Added task: {describe_task(task)}", about("task", task))

    def update_task(source: str, title: str, when: str = "", new_title: str = "", notes: str = "") -> str:
        task = _find(store.tasks(), "title", title, "open task")
        change: dict[str, Any] = {}
        if when:
            found = _strict_when(when)
            if not found.has_time and task["due"] and len(task["due"]) > 10:  # a new day keeps the old time
                found.at = datetime.combine(found.at.date(), parse_iso(task["due"]).astimezone().time())
                found.has_time = True
            change["due"] = found.due
        if new_title:
            change["title"] = new_title
        if notes:
            change["notes"] = notes
        if not change:
            raise ToolError("Say what to change: the date, the name or the notes.")
        task = store.update("task", task["id"], **change)
        return Result(f"Updated task: {describe_task(task)}", about("task", task))

    def list_tasks(source: str) -> str:
        tasks = store.tasks()
        return _bullets("Open tasks:", [describe_task(t) for t in tasks]) if tasks else "You have no open tasks."

    def task_status(source: str, title: str) -> str:
        task = _find(store.tasks() + store.tasks("done"), "title", title, "task")
        state = "is done" if task["status"] == "done" else "is still open"
        return Result(f"{describe_task(task)} {state}.", about("task", task))

    def complete_task(source: str, title: str) -> str:
        task = _find(store.tasks(), "title", title, "open task")
        store.set_task_done(task["id"], True)
        return Result(f"Completed task: {task['title']}", about("task", task))

    def delete_task(source: str, title: str) -> str:
        task = _find(store.tasks(), "title", title, "open task")
        store.delete("task", task["id"])
        return f"Deleted task: {task['title']}"

    def reminder_time(when: str) -> tuple[datetime, str | None]:
        # Repeats are read from the words in `when`. Given its own field for this, the
        # model fills in "daily" for one-off reminders.
        repeat, when = parse_repeat(when)
        now = datetime.now()
        if repeat and not when.strip():
            when = "9am"
        found = _strict_when(when)
        at = found.at
        if not found.has_time:
            at = datetime.combine(at.date(), time(9))
            if at <= now and at.date() == now.date():
                at = now + timedelta(hours=1)
        moment = at.astimezone()
        if repeat:  # first occurrence on or after the requested time
            moment = next_occurrence(moment, repeat, max(now.astimezone(), moment - timedelta(seconds=1)))
        if moment <= now.astimezone():
            raise ToolError(f"{friendly(iso(moment)).capitalize()} has already passed.")
        return moment, repeat

    def set_reminder(source: str, text: str, when: str) -> str:
        moment, repeat = reminder_time(when)
        reminder = store.create("reminder", text=text, due_at=iso(moment), repeat=repeat,
                                source=source, source_time=now_iso())
        return Result(f"Reminder set: {describe_reminder(reminder)}", about("reminder", reminder, "text"))

    def update_reminder(source: str, text: str, when: str) -> str:
        reminder = _find(store.reminders(), "text", text, "reminder")
        _, rest = parse_repeat(when)
        found = parse_when(rest)
        if found and not found.has_time:  # a new day keeps the old time
            when = f"{when} at {parse_iso(reminder['due_at']).astimezone():%H:%M}"
        moment, repeat = reminder_time(when)
        reminder = store.update("reminder", reminder["id"], due_at=iso(moment), repeat=repeat or reminder["repeat"])
        return Result(f"Reminder changed: {describe_reminder(reminder)}", about("reminder", reminder, "text"))

    def list_reminders(source: str) -> str:
        rows = store.reminders()
        return _bullets("Reminders:", [describe_reminder(r) for r in rows]) if rows else "You have no reminders set."

    def cancel_reminder(source: str, text: str) -> str:
        reminder = _find(store.reminders(), "text", text, "reminder")
        store.delete("reminder", reminder["id"])
        return f"Cancelled reminder: {reminder['text']}"

    def today(source: str) -> str:
        view = today_view(store)
        parts = []
        for key, heading in (("overdue", "Overdue:"), ("today", "Due today:"), ("upcoming", "Next 7 days:")):
            if view[key]:
                parts.append(_bullets(heading, [describe_task(t) for t in view[key]]))
        if view["reminders"]:
            parts.append(_bullets("Reminders today:", [describe_reminder(r) for r in view["reminders"]]))
        return "\n\n".join(parts) or "Nothing is due today or in the next 7 days."

    def remember(source: str, fact: str) -> str:
        if any(m["text"].lower() == fact.lower() for m in store.memories()):
            return f"I already have that saved: {fact}"
        store.create("memory", text=fact, source=source)
        return f"I'll remember: {fact}"

    def list_memories(source: str) -> str:
        rows = store.memories()
        return _bullets("What you've asked me to remember:", [m["text"] for m in rows]) if rows \
            else "You haven't asked me to remember anything yet."

    def forget(source: str, fact: str) -> str:
        memory = _find(store.memories(), "text", fact, "memory")
        store.delete("memory", memory["id"])
        return f"Forgotten: {memory['text']}"

    def search_history(source: str, query: str) -> str:
        rows = store.search_messages(query, 8)
        if not rows:
            return f"I found nothing in our past conversations about '{query}'."
        return _bullets(f"From past conversations about '{query}':", [
            f"{parse_iso(r['created_at']).astimezone():%d %b %Y}, "
            f"{'you' if r['role'] == 'user' else 'Molly'}: {' '.join(r['text'].split())[:200]}" for r in rows])

    when_help = ("Copy the user's own words for the time, such as 'tomorrow at 5pm', 'in 20 minutes' "
                 "or '3 January'. Do not convert it.")
    match_help = "Words from the {} that identify it"
    return [
        Tool("add_task", "Add something to the user's task list.", add_task,
             {"title": "Short task title, without the date", "when": f"When it is due, if stated. {when_help}",
              "notes": "Extra detail, if any"}, ("title",), direct=True),
        Tool("update_task", "Change an open task's due date, name or notes. Use this, never delete_task, when the user "
             "corrects or moves a task.", update_task,
             {"title": match_help.format("task's current title"), "when": f"The new due date. {when_help}",
              "new_title": "The new name, only if it changes", "notes": "New notes, if any"}, ("title",), direct=True),
        Tool("list_tasks", "List all open tasks with due dates.", list_tasks, read_only=True),
        Tool("complete_task", "Mark an open task as done.", complete_task,
             {"title": match_help.format("task title")}, ("title",), direct=True),
        Tool("delete_task", "Delete an open task. Only when the user says to delete or remove it.", delete_task,
             {"title": match_help.format("task title")}, ("title",), direct=True),
        Tool("task_status", "", task_status, {"title": ""}, ("title",), read_only=True, offered=False),
        Tool("set_reminder", "Notify the user at a specific time.", set_reminder,
             {"text": "What to remind the user about", "when": f"{when_help} Include words like 'every day' or 'every monday' only if the user said them."}, ("text", "when"), direct=True),
        Tool("update_reminder", "Move a pending reminder to another time.", update_reminder,
             {"text": match_help.format("reminder"), "when": f"The new time. {when_help}"}, ("text", "when"), direct=True),
        Tool("list_reminders", "List pending reminders.", list_reminders, read_only=True),
        Tool("cancel_reminder", "Cancel a pending reminder.", cancel_reminder,
             {"text": match_help.format("reminder")}, ("text",), direct=True),
        Tool("today", "Summarise overdue tasks, today's tasks and reminders, and the next 7 days.",
             today, read_only=True),
        Tool("remember", "Permanently save a fact, only when the user asks you to remember it.", remember,
             {"fact": "The fact, as a short standalone sentence"}, ("fact",), direct=True),
        Tool("list_memories", "List saved facts about the user.", list_memories, read_only=True),
        Tool("forget", "Delete a saved fact.", forget, {"fact": match_help.format("saved fact")}, ("fact",), direct=True),
        Tool("search_history", "Search past conversations with the user.", search_history,
             {"query": "A few keywords"}, ("query",), read_only=True),
    ]
