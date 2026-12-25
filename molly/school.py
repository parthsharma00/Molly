"""School: what is due, what changed, what to work on, and the calendar.

Assignments from a connected calendar become ordinary tasks, so finishing one works the same
everywhere, the phone included. Dates that are only mentioned in an email are shown as that,
never as a task. No model is involved in any of these answers.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta
from typing import Any

from . import google, ics, mail, secrets
from .checks import Change, Checks, Item, Source, SourceProblem
from .config import Config
from .control import Token
from .integrations import Integration, State, Status
from .router import Route
from .store import Store, iso, now_iso, parse_iso
from .tools import Result, Tool, ToolError, _bullets, _find, _strict_when, about, describe_task, today_view
from .when import clock, due_day, friendly, is_overdue, parse_when

BACK, AHEAD = timedelta(days=30), timedelta(days=150)  # the part of a calendar that is kept
DAY_STARTS, DAY_ENDS = time(9), time(22)  # when free time counts as usable
SHORTEST = timedelta(minutes=45)  # free time worth suggesting
_IMPORTANT = re.compile(r"\b(?:due|deadline|postpone\w*|cancel\w*|reschedul\w*|exams?|venue|extension|extended|submission|assignments?|quiz\w*|results?|urgent|mid-?terms?|finals?)\b", re.I)
_DEADLINE = re.compile(r"\b(?:due|deadline|submit(?:ted)?|submission|hand in|extended|extension|postponed)\b[^.!?]{0,90}", re.I)
CALENDARS = {"edimension": "eDimension", "myportal": "MyPortal timetable", "calendar": "Google Calendar"}


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# Sources
class CalendarSource(Source):
    def __init__(self, school: "School", id: str):
        self.school, self.id, self.label = school, id, CALENDARS[id]
        self.every_min = 120 if id == "edimension" else 30 if id == "calendar" else 360

    def ready(self) -> bool:
        return bool(secrets.load(f"calendar-{self.id}")) or (self.id == "calendar" and self.school.google.signed_in)

    def fetch(self, token: Token) -> list[Item]:
        now = datetime.now().astimezone()
        if self.id == "calendar" and self.school.google.signed_in:
            return ics.items(self.school.google.events(now - BACK, now + AHEAD), False)
        text = ics.fetch(secrets.load(f"calendar-{self.id}") or "")
        token.check()
        return ics.items(ics.events(text, now - BACK, now + AHEAD), self.id == "edimension")

    def seen(self, changes: list[Change]) -> None:
        for c in changes:
            if c.item["kind"] == "assignment":
                self.school.keep_task(c)

    def announce(self, changes: list[Change]) -> list[tuple[str, str, str]]:
        told = []
        soon = iso(datetime.now().astimezone() + timedelta(days=8))
        for c in changes:
            row = c.item
            when = row["due"] or row["starts"] or ""
            if not when or due_day(when) < date.today():
                continue
            if row["kind"] == "assignment":
                if c.what == "new":
                    told.append((f"New assignment: {row['title']}", f"Due {friendly(when)}.", row["link"]))
                elif c.what == "gone":
                    told.append((f"{row['title']} is no longer on {self.label}", "Your task is still there. Check whether it was withdrawn.", row["link"]))
                elif "due" in c.fields:
                    told.append((f"Deadline changed: {row['title']}", _moved(*c.fields["due"]), row["link"]))
            elif when <= soon:  # classes and events only matter when they are close
                if c.what == "gone":
                    told.append((f"{row['title']} is no longer on your {self.label}", f"It was {friendly(when)}.", row["link"]))
                elif "starts" in c.fields:
                    told.append((f"{row['title']} moved", _moved(*c.fields["starts"]), row["link"]))
        return told if len(told) <= 3 else [(f"{len(told)} changes on {self.label}", "; ".join(t[0] for t in told)[:240], "")]


def _moved(before: str | None, now: str | None) -> str:
    return f"{'It was ' + friendly(before) if before else 'It had no date'}, and is now {friendly(now) if now else 'without a date'}."


class EmailSource(Source):
    id, label, every_min, complete, watched = "email", "School email", 20, False, ("title",)

    def __init__(self, config: Config):
        self.config = config

    def ready(self) -> bool:
        return self.config.school_email == "outlook" or (self.config.school_email == "imap" and bool(secrets.load("email")))

    def fetch(self, token: Token) -> list[Item]:
        c = self.config
        domains = mail.domains_for(c.school_address, c.school_domains)
        if not domains:
            raise SourceProblem("I don't know which addresses are your school's. Add its domain on the School page.")
        found = mail.outlook(c.school_address, domains, token) if c.school_email == "outlook" else \
            mail.imap(c.school_server, c.school_address, secrets.load("email") or "", domains, token)
        return [to_item(m) for m in found]

    def announce(self, changes: list[Change]) -> list[tuple[str, str, str]]:
        fresh = [c.item for c in changes if c.what == "new" and c.item["kind"] == "announcement"]
        if len(fresh) > 3:
            return [(f"{len(fresh)} school emails that look important", "; ".join(i["title"] for i in fresh)[:240], "")]
        return [(i["title"], f"From {i['sender']}." + (f" It mentions {friendly(i['due'])}." if i["due"] else ""), "") for i in fresh]


def to_item(m: mail.Mail) -> Item:
    """The date is kept as a day only: the email's time may be in another time zone, so its own words are kept as well."""
    due, quote = None, ""
    for found in _DEADLINE.finditer(f"{m.subject}. {m.text}"):
        when = parse_when(found[0], m.at)
        if when and m.at.date() <= when.at.date() <= m.at.date() + timedelta(days=200):
            due, quote = when.at.date().isoformat(), found[0].strip()
            break
    kind = "announcement" if due or _IMPORTANT.search(m.subject) or mail.wanted(m.address, []) else "email"
    return Item(m.id, kind, m.subject or "(no subject)", (f"\u201c{quote}\u201d\n" if quote else "") + m.text[:300], due=due, sender=m.sender, at=iso(m.at.astimezone()))


# Services
class Connected(Integration):
    """One source, as something Molly can say she has or doesn't have."""
    private = True
    family = "school"

    def __init__(self, school: "School", id: str, can: str, connect: str, tool: str):
        self.school, self.id, self.can, self.connect, self.tool = school, id, can, connect, tool

    def status(self) -> Status:
        checks = self.school.checks
        if self.id == "calendar":
            self.can = "show your events" + (", and add or move them" if self.school.google.signed_in else "")
        if not checks.sources[self.id].ready():
            return Status(State.NOT_CONFIGURED)
        state = checks.state(self.id)
        if state["problem"] and not state["last_success"]:
            return Status(State.UNAVAILABLE, state["problem"])
        return Status(State.AVAILABLE, checks.freshness(self.id) if state["last_try"] else "The first check hasn't finished yet.")

    def match(self, text: str, named: bool) -> Route | None:
        if not named or not re.match(r"(?:what|which|show|check|list|read|open|see|look|any|anything|do|did|does|have|has|is|are|am|when|tell me)\b", text, re.I):
            return None
        route = self.school.route(text)
        if route:
            return route
        if self.id in ("calendar", "myportal"):
            return Route("agenda", {"day": _period(text) or "today"})
        return Route(self.tool, {})


_P = r"(?P<period>today|tomorrow|this week|next week|this month|over the (?:break|holidays?)|soon)"
_THING = r"(?:assignments?|homework|work|deadlines?|coursework|projects?|submissions?)"
_ROUTES = [(re.compile(p, re.I), tool) for p, tool in [
    (rf"(?:what(?:'s| is| are|'re)?|which|do i have|is|are)(?: there)?(?: my| the)?(?: any(?:thing)?)?(?: {_THING})?(?: is| are)? (?:due|to hand in)(?: {_P})?", "whats_due"),
    (rf"(?:what|show|list)(?: me)?(?:'s| are| is)?(?: my| the)? (?:upcoming )?deadlines?(?: {_P})?", "whats_due"),
    (rf"(?:did|have|has|are|were)(?: there)?(?: any| my| the| been)* (?:deadlines?|due dates?|dates?)(?: \w+)? (?:change[ds]?|move[ds]?|been (?:changed|moved|extended))(?: \w+){{0,3}}"
     r"|(?:any|what|which) (?:deadlines?|due dates?)(?: have| has| been)* (?:changes?|changed|moved)(?: \w+){0,3}|any changes? to (?:my |the )?deadlines?", "deadline_changes"),
    (rf"(?:what|which|any|are there(?: any)?|do i have(?: any)?|show me(?: the| my)?|have)(?: the)? new {_THING}(?: (?:were|was|have been|has been|are|did i get|do i have))?(?: \w+){{0,4}}", "new_assignments"),
    (r"(?:what|which|show me|list)(?: of)?(?: my| the)? (?:projects?|assignments?)(?: do i have)?(?: are| is)?(?: that are| which are)?(?: still)? (?:un-?finished|not (?:finished|done)|open|incomplete|outstanding|left)(?: \w+){0,2}", "unfinished"),
    (r"what (?:should|shall|do|can) i (?:work on|focus on|start with|tackle)(?: first| next| now)?(?: today| now| next| first)?|what should i do (?:today|now|next|first)|where should i start(?: today)?", "work_on"),
    (r"(?:any|what|show me|are there(?: any)?)(?: the| my)?(?: new| latest| recent)* (?:school )?(?:announcements?|notices?)(?: \w+){0,4}", "announcements"),
    (r"(?:when|what times?) am i free(?: (?P<day>.+))?|(?:do i have|find)(?: me)?(?: any| some)? free time(?: (?P<day2>.+))?", "free_time"),
    (rf"(?:what|which) (?:classes|lessons|lectures|meetings|events)(?: do i have| are there| have i got)?(?: on)?(?: (?P<day>.+))?", "agenda"),
    (r"(?:plan|schedule|book|find)(?: me)?(?: an?| some)? (?:study|work|revision)(?: session| time| block)?s? (?:for|on|to (?:do|finish)) (?P<subject>.+)", "plan_study"),
]]


def _period(text: str) -> str:
    m = re.search(rf"\b{_P}\b|\bon (?P<on>\w+)$", text, re.I)
    return (m["period"] or m["on"] or "").lower() if m else ""


class SchoolAnswers(Integration):
    id, label, private = "school", "School", True
    can = "say what is due, what changed, what's new, when you are free and what to work on"
    _ABOUT = re.compile(r"\b(?:class(?:es)?|lectures?|lessons?|coursework|free time|study (?:session|time|plan)|announcements?|timetable|"
                        r"meetings?|appointments?)\b", re.I)

    def __init__(self, school: "School"):
        self.school = school

    def status(self) -> Status:
        on = self.school.connected()
        return Status(State.AVAILABLE, f"This uses {', '.join(self.school.checks.sources[i].label for i in on)} and your own tasks." if on else
                      "No school service is connected, so this uses only your own tasks.")

    def match(self, text: str, named: bool) -> Route | None:
        return self.school.route(text)

    def about(self, text: str) -> bool:
        return bool(self._ABOUT.search(text))

    def tools(self) -> list[Tool]:
        s = self.school
        when = "Copy the user's own words, such as 'tomorrow at 3pm'. Do not convert it."
        return [
            Tool("whats_due", "Everything due in a period: tasks, assignments, and dates mentioned in school email.", s.whats_due,
                 {"period": "today, tomorrow, this week, next week or all"}, read_only=True, direct=True),
            Tool("deadline_changes", "Deadlines and classes that changed in the last two weeks.", s.deadline_changes, read_only=True, direct=True),
            Tool("new_assignments", "Assignments that appeared in the last week.", s.new_assignments, read_only=True, direct=True),
            Tool("unfinished", "All unfinished assignments and tasks.", s.unfinished, read_only=True, direct=True),
            Tool("work_on", "What to work on now, and when there is time for it.", s.work_on, read_only=True, direct=True),
            Tool("announcements", "Recent school emails that look important.", s.announcements, read_only=True, direct=True),
            Tool("agenda", "Classes and events on a day.", s.agenda, {"day": "today, tomorrow, this week, or a day in the user's words"}, read_only=True, direct=True),
            Tool("free_time", "When the user is free on a day.", s.free_time, {"day": "today, tomorrow, or a day in the user's words"}, read_only=True, direct=True),
            Tool("add_event", "Add an event to Google Calendar. For things that happen at a time, not things to finish.", s.add_event,
                 {"title": "Short title", "when": when, "minutes": "Length in minutes, if stated", "anyway": "yes, only if the user said to add it despite a clash"}, ("title", "when"), direct=True),
            Tool("move_event", "Move an event in Google Calendar to another time.", s.move_event,
                 {"title": "Words from the event's title", "when": when, "anyway": "yes, only if the user said to move it despite a clash"}, ("title", "when"), direct=True),
            Tool("plan_study", "Find free time to work on something, and put it in Google Calendar.", s.plan_study,
                 {"subject": "What to work on", "minutes": "Length in minutes, if stated"}, ("subject",), direct=True),
        ]


class School:
    def __init__(self, store: Store, config: Config, checks: Checks):
        self.store, self.config, self.checks = store, config, checks
        self.google = google.Google()
        for id in CALENDARS:
            checks.add(CalendarSource(self, id))
        checks.add(EmailSource(config))

    def service(self, id: str) -> Integration:
        return next(i for i in self._services if i.id == id)

    def services(self) -> list[Integration]:
        page = "on the School page"
        self._services = [
            SchoolAnswers(self),
            Connected(self, "edimension", "show eDimension deadlines from its calendar link", f"Paste eDimension's calendar link {page}.", "new_assignments"),
            Connected(self, "myportal", "show your MyPortal timetable from an exported calendar", f"I can't sign in to MyPortal itself. Add an exported timetable {page}.", "agenda"),
            Connected(self, "email", "read school email, without sending or changing any", f"Set it up {page}.", "announcements"),
            Connected(self, "calendar", "show your events", f"Connect it {page}.", "agenda"),
        ]
        return self._services

    def connected(self) -> list[str]:
        return [i for i in (*CALENDARS, "email") if self.checks.sources[i].ready()]

    def route(self, text: str) -> Route | None:
        for pattern, tool in _ROUTES:
            if m := pattern.fullmatch(text):
                said = {k.rstrip("2"): v for k, v in m.groupdict().items() if v}
                if "day" in said and not self._days(said["day"], strict=False):
                    return None
                return Route(tool, said)
        return None

    # Connecting. A link to a private calendar works like a password, so it is kept like one.
    def connect_calendar(self, id: str, place: str) -> None:
        """Raises SourceProblem if it can't be read."""
        ics.fetch(place)
        secrets.save(f"calendar-{id}", place)
        self.checks.soon()

    def disconnect(self, id: str) -> None:
        if id == "email":
            self.config.school_email = "off"
            self.config.save()
            secrets.delete("email")
        else:
            secrets.delete(f"calendar-{id}")
            if id == "calendar":
                self.google.sign_out()
        self.checks.forget(id)

    # Assignments as tasks
    def keep_task(self, change: Change) -> None:
        row = change.item
        task = self.store.get("task", row["task_id"]) if row["task_id"] else None
        if change.what == "gone":
            return
        if task is None and not row["task_id"]:
            if not row["due"] or is_overdue(row["due"]):
                return
            task = self.store.create("task", title=row["title"], notes=" ".join(filter(None, [row["grp"], row["link"]])), due=row["due"], source=row["source"],
                                     source_ref=row["id"], source_time=now_iso())
            with self.store.lock:
                self.store.db.execute("UPDATE source_item SET task_id=? WHERE source=? AND id=?", (task["id"], row["source"], row["id"]))
        elif task and not task["deleted_at"] and {"due", "title"} & change.fields.keys():
            self.store.update("task", task["id"], due=row["due"], title=row["title"])

    # Answers
    def _fresh(self, *ids: str) -> str:
        """How current an answer is. Always part of it, so that old data is never passed off as new."""
        lines, good = [], {}
        for id in ids or (*CALENDARS, "email"):
            source = self.checks.sources[id]
            if source.ready():
                state = self.checks.state(id)
                if state["problem"]:
                    lines.append(f"{source.label}: {self.checks.freshness(id)}")
                elif state["last_success"]:
                    good.setdefault(friendly(state["last_success"]), []).append(source.label)
                else:
                    lines.append(f"{source.label} hasn't been checked yet.")
        for when, labels in good.items():
            lines.append(f"{' and '.join(filter(None, [', '.join(labels[:-1]), labels[-1]]))} {'was' if len(labels) == 1 else 'were'} checked {when}.")
        return "\n".join(lines) or ("No school service is connected, so this is only from your own tasks." if not ids else "")

    def whats_due(self, source: str, period: str = "") -> str:
        today = date.today()
        period = period.lower()
        sunday = today + timedelta(days=6 - today.weekday())
        first, last, words = {
            "today": (today, today, "today"), "tomorrow": (today + timedelta(days=1), today + timedelta(days=1), "tomorrow"),
            "this week": (today, sunday, "this week"), "next week": (sunday + timedelta(days=1), sunday + timedelta(days=7), "next week"),
            "this month": (today, (today.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1), "this month"),
        }.get(period, (today, today + timedelta(days=3650), "coming up"))
        tasks = [t for t in self.store.tasks() if t["due"]]
        late = [t for t in tasks if is_overdue(t["due"])] if first == today else []
        due = [t for t in tasks if t not in late and first <= due_day(t["due"]) <= last]
        parts = [_bullets("Overdue:", [describe_task(t) for t in late])] if late else []
        parts.append(_bullets(f"Due {words}:" if words != "coming up" else "Coming up:", [describe_task(t) for t in due]) if due else
                     f"Nothing {'else ' if late else ''}is due {words}." if words != "coming up" else "Nothing with a date is coming up.")
        if mentioned := self.checks.items("source='email' AND due>=? AND due<=?", first.isoformat(), last.isoformat()):
            parts.append(_bullets("Mentioned in emails, so check the original:", [f"{i['title']}, from {i['sender']}: {i['detail'].splitlines()[0]}" for i in mentioned[:6]]))
        if words == "this week" and (later := [t for t in tasks if due_day(t["due"]) > last]):
            parts.append(f"After that, the next one is {describe_task(later[0])}.")
        return Result("\n\n".join([*parts, self._fresh()]), about("task", due[0]) if len(due) == 1 and not late else None)

    def deadline_changes(self, source: str) -> str:
        since = iso(datetime.now().astimezone() - timedelta(days=14))
        lines = []
        for row in self.store.query("SELECT * FROM source_item WHERE source<>'email' AND (changed_at>=? OR gone_at>=?) ORDER BY COALESCE(due, starts)", (since, since)):
            when = row["due"] or row["starts"]
            if row["gone_at"]:
                if when and due_day(when) >= date.today() and row["kind"] == "assignment":
                    lines.append(f"{row['title']}: no longer listed. It was due {friendly(when)}.")
                continue
            field = "due" if row["kind"] == "assignment" else "starts"
            moves = [h["fields"][field] for h in json.loads(row["changes"]) if h["at"] >= since and field in h["fields"]]
            if moves and moves[0][0] != row[field]:
                lines.append(f"{row['title']}: {_moved(moves[0][0], row[field])}")
        emails = [i for i in self._emails(14) if re.search(r"\b(?:extend\w*|extension|postpone\w*|reschedul\w*|moved|changed?|cancel\w*)\b", i["title"], re.I)]
        if not self.connected():
            return "No school service is connected, so I can't see deadline changes. You can connect them on the School page."
        parts = [_bullets("Changed in the last two weeks:", lines) if lines else "No deadlines or classes have changed in the last two weeks."]
        if emails:
            parts.append(_bullets("These emails may also be about a change:", [f"{i['title']}, from {i['sender']}" for i in emails]))
        return "\n\n".join([*parts, self._fresh()])

    def new_assignments(self, source: str) -> str:
        if not self.connected():
            return "No school service is connected, so I can't see new assignments. You can connect them on the School page."
        rows = self.checks.items("kind='assignment' AND first_seen>=?", iso(datetime.now().astimezone() - timedelta(days=7)))
        rows = [r for r in rows if r["due"] and not is_overdue(r["due"])]
        return "\n\n".join([_bullets("New in the last 7 days:", [f"{r['title']} (due {friendly(r['due'])})" for r in rows]) if rows else
                            "No new assignments in the last 7 days.", self._fresh("edimension", "email")]).strip()

    def unfinished(self, source: str) -> str:
        tasks = self.store.tasks()
        school = [t for t in tasks if t["source"] in CALENDARS]
        other = [t for t in tasks if t not in school]
        parts = [_bullets(h, [describe_task(t) for t in rows]) for h, rows in (("Unfinished school work:", school), ("Your other open tasks:", other)) if rows]
        return "\n\n".join([*(parts or ["You have nothing unfinished."]), self._fresh("edimension")]).strip()

    def _emails(self, days: int) -> list[dict[str, Any]]:
        rows = self.checks.items("source='email' AND kind='announcement' AND at>=?", iso(datetime.now().astimezone() - timedelta(days=days)))
        return sorted(rows, key=lambda r: r["at"], reverse=True)

    def announcements(self, source: str) -> str:
        if "email" not in self.connected():
            return "School email isn't connected, so I can't see announcements. You can set it up on the School page."
        rows = self._emails(7)
        lines = [f"{r['title']}, from {r['sender']}, {friendly(r['at'])}" + (f". It mentions {friendly(r['due'])}" if r["due"] else "") for r in rows[:8]]
        return "\n\n".join([_bullets("Important school emails from the last 7 days:", lines) if lines else "No school emails from the last 7 days look important.", self._fresh("email")])

    # Calendar
    def _days(self, text: str, strict: bool = True) -> tuple[date, date] | None:
        text, today = (text or "today").lower().strip(" ?."), date.today()
        if text in ("this week", "week"):
            return today, today + timedelta(days=6 - today.weekday())
        if text == "next week":
            monday = today + timedelta(days=7 - today.weekday())
            return monday, monday + timedelta(days=6)
        try:
            day = _strict_when(text).at.date()
            return day, day
        except ToolError:
            if strict:
                raise
            return None

    def events(self, first: date, last: date) -> list[dict[str, Any]]:
        start, end = (datetime.combine(d, time()).astimezone() for d in (first, last + timedelta(days=1)))
        rows = [r for r in self.checks.items("kind='event' AND starts IS NOT NULL") if _start(r) < end and max(_end(r), _start(r) + timedelta(seconds=1)) > start]
        seen, found = set(), []
        for r in sorted(rows, key=_start):  # the same class may be in two calendars
            key = (r["title"].lower(), r["starts"])
            if key not in seen:
                seen.add(key)
                found.append(r)
        return found

    def _need_calendar(self) -> None:
        if not any(i in self.connected() for i in ("calendar", "myportal")):
            raise ToolError("No calendar or timetable is connected, so I can't see your events. You can connect one on the School page.")

    def agenda(self, source: str, day: str = "today") -> str:
        self._need_calendar()
        first, last = self._days(day)
        rows = self.events(first, last)
        words = friendly(first.isoformat()) if first == last else day
        lines = [describe_event(r, first != last) for r in rows]
        return "\n\n".join([_bullets(f"{words[:1].upper()}{words[1:]}:", lines) if lines else f"Nothing is in your calendar {'for ' if first == last and first > date.today() + timedelta(days=1) else ''}{words}.",
                            self._fresh("calendar", "myportal")])

    def _gaps(self, day: date, busy: list[dict[str, Any]] | None = None) -> list[tuple[datetime, datetime]]:
        at, end = (datetime.combine(day, t).astimezone() for t in (DAY_STARTS, DAY_ENDS))
        now = datetime.now().astimezone()
        if day == now.date():
            at = max(at, (now + timedelta(minutes=15 - now.minute % 15)).replace(second=0, microsecond=0))
        gaps = []
        for r in self.events(day, day) if busy is None else busy:
            if len(r["starts"]) == 10:  # a birthday or a holiday doesn't fill the day
                continue
            if _start(r) - at >= SHORTEST:
                gaps.append((at, min(_start(r), end)))
            at = max(at, _end(r))
        if end - at >= SHORTEST:
            gaps.append((at, end))
        return gaps

    def free_time(self, source: str, day: str = "today") -> str:
        self._need_calendar()
        first, last = self._days(day)
        lines = []
        for n in range((last - first).days + 1):
            d = first + timedelta(days=n)
            gaps = "; ".join(f"{clock(a)} to {clock(b)}" for a, b in self._gaps(d))
            lines.append(f"{friendly(d.isoformat()).capitalize()}: {gaps or 'nothing longer than 45 minutes'}")
        return "\n\n".join([_bullets("Free between 9 AM and 10 PM:", lines), self._fresh("calendar", "myportal")])

    def _clash(self, start: datetime, end: datetime, but: str = "") -> str:
        rows = [r for r in self.events(start.date(), end.date()) if len(r["starts"]) > 10 and r["id"] != but and _start(r) < end and _end(r) > start]
        return " and ".join(describe_event(r) for r in rows)

    def _need_google(self) -> None:
        if not self.google.signed_in:
            raise ToolError("I can't change your calendar yet. Sign in to Google on the School page first."
                            + (" The calendar link I have only lets me read it." if "calendar" in self.connected() else ""))

    def add_event(self, source: str, title: str, when: str, minutes: str = "", anyway: str = "") -> str:
        self._need_google()
        found = _strict_when(when)
        try:
            length = timedelta(minutes=max(5, min(1440, int(re.sub(r"\D", "", minutes) or 60))))
        except ValueError:
            length = timedelta(hours=1)
        start = found.at.astimezone() if found.has_time else found.at.date()
        end = start + (length if found.has_time else timedelta(days=1))
        clash = self._clash(start, end) if found.has_time and not anyway else ""
        if clash:
            raise ToolError(f"Not added, because it clashes with {clash}. Say \"add it anyway\" or give me another time.")
        return self._saved(lambda: self.google.add(title, start, end), "Added to your calendar")

    def move_event(self, source: str, title: str, when: str, anyway: str = "") -> str:
        self._need_google()
        rows = [r for r in self.checks.items("source='calendar' AND starts IS NOT NULL") if _end(r) > datetime.now().astimezone()]
        if title not in [r["id"] for r in rows]:  # of a repeating event, the next one is meant
            first: dict[str, dict] = {}
            for r in sorted(rows, key=_start):
                first.setdefault(r["title"].lower(), r)
            rows = list(first.values())
        row = _find(rows, "title", title, "event in Google Calendar")
        found = _strict_when(when)
        if len(row["starts"]) == 10:
            start, length = found.at.date(), timedelta(days=(_end(row) - _start(row)).days or 1)
        else:
            old = _start(row)
            start, length = (found.at if found.has_time else datetime.combine(found.at.date(), old.time())).astimezone(), _end(row) - old
            clash = "" if anyway else self._clash(start, start + length, row["id"])
            if clash:
                raise ToolError(f"Not moved, because it would clash with {clash}. Say \"move it anyway\" or give me another time.")
        return self._saved(lambda: self.google.move(row["id"], start, start + length), "Moved")

    def also_events(self, update_task: Any) -> Any:
        """update_task, but a name that is an event leads the model to the right tool."""
        def run(source: str, title: str, **rest: str) -> str:
            try:
                return update_task(source=source, title=title, **rest)
            except ToolError:
                rows = {r["title"].lower(): r for r in self.checks.items("source='calendar' AND starts IS NOT NULL") if _end(r) > datetime.now().astimezone()}
                try:
                    found = _find(list(rows.values()), "title", title, "event")
                except ToolError:
                    found = None
                if not found:
                    raise
                raise ToolError(f"\"{found['title']}\" is a calendar event, not a task. Call move_event with title \"{found['title']}\".") from None
        return run

    def _saved(self, change: Any, done: str) -> str:
        try:
            event = change()
        except SourceProblem as exc:
            raise ToolError(str(exc)) from None
        self.checks.put("calendar", ics.items([event], False)[0])
        return f"{done}: {describe_event(event, True)}"

    def plan_study(self, source: str, subject: str, minutes: str = "") -> str:
        self._need_calendar()
        length = timedelta(minutes=max(15, min(240, int(re.sub(r"\D", "", minutes)[:4] or 60))))
        try:
            task = _find(self.store.tasks(), "title", subject, "task")
        except ToolError:
            task = None
        last = date.today() + timedelta(days=6)
        if task and task["due"] and not is_overdue(task["due"]):
            last = min(last, due_day(task["due"]))
        for n in range((last - date.today()).days + 1):
            for a, b in self._gaps(date.today() + timedelta(days=n)):
                if task and task["due"] and len(task["due"]) > 10 and not is_overdue(task["due"]):
                    b = min(b, parse_iso(task["due"]).astimezone())
                if b - a >= length:
                    title = f"Work on {task['title'] if task else subject}"
                    if self.google.signed_in:
                        return self._saved(lambda: self.google.add(title, a, a + length), "Planned, and added to your calendar")
                    return f"You're free {friendly(iso(a))} until {clock(b)}. That fits {int(length.total_seconds() // 60)} minutes for {task['title'] if task else subject}. " \
                           "I can only read your calendar, so nothing was added."
        raise ToolError(f"I found no free {int(length.total_seconds() // 60)} minutes {'before it is due' if task and task['due'] else 'in the next 7 days'}.")

    # The day
    def _ranked(self) -> list[dict[str, Any]]:
        tasks = self.store.tasks()
        dated = sorted((t for t in tasks if t["due"]), key=lambda t: (due_day(t["due"]), len(t["due"]) == 10, t["due"]))
        return dated + sorted((t for t in tasks if not t["due"]), key=lambda t: t["created_at"])

    def work_on(self, source: str = "") -> str:
        tasks = self._ranked()
        if not tasks:
            return "Nothing is on your list. Enjoy it, or tell me what's on your mind and I'll add it.\n\n" + self._fresh()
        first = tasks[0]
        lines = [f"Start with **{first['title']}**" + (f", which {'was' if is_overdue(first['due']) else 'is'} due {friendly(first['due'])}." if first["due"] else ". Nothing on your list has a date, and this has waited longest.")]
        if then := [t for t in tasks[1:3] if t["due"]]:
            lines.append(f"Then {' and '.join(describe_task(t) for t in then)}.")
        if any(i in self.connected() for i in ("calendar", "myportal")):
            gaps = self._gaps(date.today())
            lines.append(f"You're free from {clock(gaps[0][0])} to {clock(gaps[0][1])} today." if gaps else "Your calendar has no long gap left today, so pick one small part of it.")
        lines.append("Give it 25 minutes first. You can stop or carry on after that.")
        return Result(" ".join(lines) + "\n\n" + self._fresh(), about("task", first))

    def today(self, source: str = "") -> str:
        view = today_view(self.store)
        parts = []
        if rows := self.events(date.today(), date.today()):
            parts.append(_bullets("In your calendar:", [describe_event(r) for r in rows]))
        for key, heading in (("overdue", "Overdue:"), ("today", "Due today:"), ("upcoming", "Next 7 days:")):
            if view[key]:
                parts.append(_bullets(heading, [describe_task(t) for t in view[key]]))
        if view["reminders"]:
            parts.append(_bullets("Reminders today:", [f"{r['text']} ({clock(parse_iso(r['due_at']))})" for r in view["reminders"]]))
        if mentioned := self.checks.items("source='email' AND due=?", date.today().isoformat()):
            parts.append(_bullets("Emails that mention today:", [f"{i['title']}, from {i['sender']}" for i in mentioned[:5]]))
        text = "\n\n".join(parts) or "Nothing is due today or in the next 7 days."
        return f"{text}\n\n{self._fresh()}" if self.connected() else text

    def briefing(self, extra: list[str]) -> str:
        now = datetime.now()
        parts = [f"It's {now:%A}, {now.day} {now:%B}.", self.today()]
        news = [n for n in self.checks.notices(datetime.now().astimezone() - timedelta(hours=14), 8) if not n["title"].endswith("is connected")]
        if news:
            parts.append(_bullets("Since last night:", [n["title"] for n in news]))
        if extra:
            parts.append(_bullets("Also:", extra))
        if tasks := [t for t in self._ranked() if t["due"]]:
            parts.append(f"If you only do one thing, make it **{tasks[0]['title']}**. Twenty-five minutes is a good start.")
        return "\n\n".join(parts)

    def review(self) -> str:
        today, tomorrow = date.today(), date.today() + timedelta(days=1)
        done = [t for t in self.store.tasks("done") if t["completed_at"] and due_day(t["completed_at"]) == today]
        parts = [_bullets(f"You finished {plural(len(done), 'thing')} today:", [t["title"] for t in done])] if done else []
        tasks = [t for t in self.store.tasks() if t["due"]]
        if left := [t for t in tasks if due_day(t["due"]) <= today]:
            parts.append(_bullets("Still open:", [describe_task(t) for t in left]) + "\n\nIf one of these can wait, tell me the new day and I'll move it.")
        coming = [describe_event(r) for r in self.events(tomorrow, tomorrow)] + [describe_task(t) for t in tasks if due_day(t["due"]) == tomorrow]
        parts.append(_bullets("Tomorrow:", coming) if coming else "Nothing is planned for tomorrow yet.")
        return "\n\n".join(parts)


def _start(row: dict[str, Any]) -> datetime:
    return _at(row["starts"])


def _end(row: dict[str, Any]) -> datetime:
    return _at(row["ends"] or row["starts"])


def _at(text: str) -> datetime:
    return datetime.combine(date.fromisoformat(text), time()).astimezone() if len(text) == 10 else parse_iso(text).astimezone()


def describe_event(row: dict[str, Any], day: bool = False) -> str:
    place = (row.get("place") or (row.get("detail") or "").split("\n")[0])[:60] if row.get("place") else ""
    when = "all day" if len(row["starts"]) == 10 else f"{clock(_start(row))} to {clock(_end(row))}"
    if day:
        when = f"{friendly(_start(row).date().isoformat())}, {when}"
    return f"{row['title']} ({when}{', ' + place if place else ''})"
