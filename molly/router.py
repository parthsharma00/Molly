"""Instant command matching, with no model involved.

The two-tier idea (match common commands locally, send the rest to a language
model) and the filler-word stripping come from Synergy's core/brain.py. Unlike
Synergy, patterns must match the whole command, so open questions are never
mistaken for commands. This is also what keeps Molly useful with no model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from .when import parse_repeat, parse_when

HELP = """Commands that always work, even without the language model:
- **Tasks:** "add task finish lab report by Friday 5pm", "list my tasks", "mark lab report as done", "delete task lab report"
- **Reminders:** "remind me to call mum tomorrow at 7pm", "remind me every weekday at 9am to check email", "list reminders", "cancel reminder call mum"
- **Your day:** "what's on today"
- **Memory:** "remember that my studio group meets on Tuesdays", "what do you remember", "forget studio group"
- **History:** "search history for lab report"
- **WhatsApp:** "search whatsapp for deposit" (chats you imported on Windows)
- **Control:** "stop", "resume"

Anything else goes to the local language model."""


@dataclass
class Route:
    tool: str | None = None
    args: dict[str, str] = field(default_factory=dict)
    reply: str | None = None  # a direct answer, when no tool is needed
    pending: tuple[str, dict[str, str]] | None = None  # the reply asks for what this action still needs


FILLER = re.compile(r"^(?:(?:hey|hi|ok|okay)\s+molly|molly|can you|could you|would you|will you|please)\b[\s,.!]*", re.I)
STOP = re.compile(r"(?:stop|halt)(?: (?:everything|all|now|it|that|molly))*|cancel everything", re.I)
RESUME = re.compile(r"resume(?: molly| everything)?", re.I)

_MY = r"(?:(?:all |of )*(?:my|the) )?(?:open |pending )?"
_SHOW = r"(?:(?:list|show|show me|read|read me|tell me|what are|what're) )"
SIMPLE = [(re.compile(p, re.I), name) for p, name in [
    (rf"{_SHOW}?{_MY}(?:tasks|to-?dos|to-?do list|task list)", "list_tasks"),
    (r"what (?:tasks )?do i have to do", "list_tasks"),
    (rf"{_SHOW}?{_MY}reminders", "list_reminders"),
    (r"(?:what(?:'s| is)|what do i have)(?: on| due| happening)?(?: for)? today|(?:my |daily |today's )?(?:briefing|agenda)"
     r"|what(?:'s| is) on my (?:plate|agenda)(?: today)?|brief me", "today"),
    (r"what do you (?:remember|know)(?: about me)?|(?:list|show) (?:my |your )?memories", "list_memories"),
]]
WITH_TEXT = [(re.compile(p, re.I | re.S), name, arg) for p, name, arg in [
    (r"(?:mark|set) (?:the )?(?:task )?(.+?)(?: task)? (?:as |to )?(?:done|complete|completed|finished)", "complete_task", "title"),
    (r"(?:complete|finish|tick off|check off) (?:the |my )?task:? (.+)", "complete_task", "title"),
    (r"(?:delete|remove|cancel) (?:the |my )?task:? (.+)", "delete_task", "title"),
    (r"(?:delete|remove|cancel) (?:the |my )?reminder:?(?: (?:to|about|for))? (.+)", "cancel_reminder", "text"),
    (r"remember(?: that)?:? (?!to\b|when\b|how\b|what\b|the time\b)(.+)", "remember", "fact"),
    (r"forget (?:that |about )(.+)", "forget", "fact"),
    (r"(?:search|look in|check) (?:my |the )?whats ?app(?: chats| messages)?(?: for| about)? (.+)", "search_whatsapp", "query"),
    (r"search (?:my |our |the )?(?:chat |conversation )?(?:history|conversations|chats)(?: for| about)? (.+)", "search_history", "query"),
]]
ADD_TASK = [re.compile(p, re.I | re.S) for p in [
    r"(?:at|ad|had|and) (?:a )?task\b[:,]?\s*(.+)",  # how speech recognition mishears "add task"
    r"(?:add|create|make|new)(?: a| an)?(?: new)? (?:task|to-?do)\b(?: called| to)?[:,]?\s*(.+)",
    r"(?:task|to-?do)[:,]\s*(.+)",
    r"(?:add|put) (.+?) (?:to|on|in) (?:my |the )?(?:tasks|task list|to-?dos|to-?do list|list of tasks)(?P<tail>.*)",
]]
REMIND = re.compile(r"(?:remind me|set (?:a |an )?reminder|(?:add|create) (?:a |an )?reminder)\b[:,]?\s*(.*)", re.I | re.S)


def clean(text: str) -> str:
    text = text.strip().replace("\u2019", "'")
    while (stripped := FILLER.sub("", text, count=1)) != text:
        text = stripped
    return text.strip().rstrip(".!?").strip()


def is_stop(text: str) -> bool:
    return bool(STOP.fullmatch(clean(text)))


def is_resume(text: str) -> bool:
    return bool(RESUME.fullmatch(clean(text)))


def match(text: str) -> Route | None:
    """The command in text, or None if it needs the model."""
    text = clean(text)
    if re.fullmatch(r"help|(?:what can you do|commands)", text, re.I):
        return Route(reply=HELP)
    if re.fullmatch(r"what(?:'s| is) the time(?: now)?|what time is it(?: now)?", text, re.I):
        return Route(reply=f"It's {datetime.now().strftime('%I:%M %p').lstrip('0')}.")
    if re.fullmatch(r"what(?:'s| is) (?:the|today's) date(?: today)?|what day is it(?: today)?", text, re.I):
        now = datetime.now()
        return Route(reply=f"It's {now:%A}, {now.day} {now:%B %Y}.")
    for pattern, name in SIMPLE:
        if pattern.fullmatch(text):
            return Route(name)
    if m := REMIND.fullmatch(text):
        return _reminder(m[1])
    for pattern in ADD_TASK:
        if m := pattern.fullmatch(text):
            return _task(m[1] + (m.groupdict().get("tail") or ""))
    for pattern, name, arg in WITH_TEXT:
        if m := pattern.fullmatch(text):
            return Route(name, {arg: m[1].strip(" \"'")})
    return None


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _stamp(found) -> str:
    return found.at.strftime("%Y-%m-%dT%H:%M" if found.has_time else "%Y-%m-%d")


def _task(body: str) -> Route:
    found = parse_when(body)
    title = found.rest if found else body.strip()
    if not title:
        return Route(reply="What should the task be called?", pending=("add_task", {}))
    return Route("add_task", {"title": _capital(title), **({"when": _stamp(found)} if found else {})})


def _reminder(body: str) -> Route:
    repeat, rest = parse_repeat(body)
    found = parse_when(rest)
    subject = re.sub(r"^(?:to|that|about|of|for)\s+", "", (found.rest if found else rest).strip(), flags=re.I)
    subject = re.sub(r"\s+(?:to|at|on)$", "", subject)
    if not subject:
        return Route(reply="What should I remind you about?", pending=("set_reminder", {}))
    if not found and not repeat:
        return Route(reply='When should I remind you? For example: "remind me to '
                           f'{subject} tomorrow at 9am".', pending=("set_reminder", {"text": _capital(subject)}))
    when = _stamp(found) if found else "9am"
    return Route("set_reminder", {"text": _capital(subject), "when": f"{repeat} {when}" if repeat else when})
