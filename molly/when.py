"""Plain-English dates and times, without a model.

Used for typed commands and for the model's tool arguments, so a language model
never has to do date arithmetic. Day-first dates (25/12) are assumed.

A due value is stored as either "YYYY-MM-DD" (a whole day, wherever you are)
or a UTC timestamp (an exact moment).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from .store import iso, parse_iso

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july",
          "august", "september", "october", "november", "december"]
NUMBERS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
NUMBERS |= {"a": 1, "an": 1, "half an": 0.5, "half a": 0.5, "a couple of": 2, "fifteen": 15,
            "twenty": 20, "thirty": 30, "forty": 40, "forty five": 45, "forty-five": 45,
            "fifty": 50, "sixty": 60, "ninety": 90}

_NUM = r"(?:\d+(?:\.\d+)?|" + "|".join(sorted(map(re.escape, NUMBERS), key=len, reverse=True)) + ")"
_UNIT = r"(?:minutes?|mins?|hours?|hrs?|days?|weeks?)"
_AMOUNT = rf"({_NUM})\s*({_UNIT})\b"
_MONTH = r"(" + "|".join(f"{m}|{m[:3]}" + ("|sept" if m == "september" else "") for m in MONTHS) + r")\b\.?"
_PRE = r"(?:\b(?:on|by|due|for|before)\s+)?"
_YEAR = r"(?:,?\s+(20\d\d))?"

RELATIVE = [re.compile(rf"\bin\s+{_AMOUNT}(?:\s*(?:and\s+)?{_AMOUNT})?", re.I),
            re.compile(rf"\b{_AMOUNT}(?:\s*(?:and\s+)?{_AMOUNT})?\s+from now\b", re.I)]
ISO_DATE = re.compile(_PRE + r"\b(20\d\d)-(\d\d)-(\d\d)(?:T(?=\d)|\b)", re.I)
SLASH_DATE = re.compile(_PRE + r"\b(\d{1,2})/(\d{1,2})(?:/(20\d\d))?\b", re.I)
DAY_MONTH = re.compile(_PRE + rf"\b(?:the\s+)?(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}{_YEAR}", re.I)
MONTH_DAY = re.compile(_PRE + rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?!:){_YEAR}", re.I)
NAMED = re.compile(_PRE + r"\b(day after tomorrow|tomorrow|today|tonight|next week)\b", re.I)
WEEKDAY = re.compile(_PRE + r"\b(?:(this|next)\s+)?(" + "|".join(DAYS) + r")\b", re.I)
SHORT_DAY = re.compile(r"\b(?:(?:on|by|due|for|before)\s+(?:(this|next)\s+)?|(this|next)\s+)"
                       r"(mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)\b", re.I)
_AT = r"(?:\b(?:at|by|around|before)\s+)?"
CLOCK = re.compile(_AT + r"\b(\d{1,2})(?:[:.](\d\d))?\s*(a\.?m\b\.?|p\.?m\b\.?)", re.I)
CLOCK24 = re.compile(_AT + r"\b(\d{1,2}):(\d\d)(?::\d\d)?\b", re.I)
BARE_HOUR = re.compile(r"\bat\s+(\d{1,2}|" + "|".join(
    "one two three four five six seven eight nine ten eleven twelve".split()) +
    r")(?:\s+o'?clock)?\b(?!\s*[%/.:]\d)", re.I)
NOON = re.compile(_AT + r"\b(noon|midday|midnight)\b", re.I)
PART = re.compile(r"\b(?:in the |this )?(morning|afternoon|evening|night)\b", re.I)
PART_TIME = {"morning": 9, "afternoon": 14, "evening": 18, "night": 20}


@dataclass
class When:
    at: datetime  # local, naive
    has_time: bool
    rest: str  # the text with the date and time removed

    @property
    def due(self) -> str:
        return iso(self.at.astimezone()) if self.has_time else self.at.date().isoformat()


def _number(text: str) -> float:
    text = text.lower()
    return NUMBERS[text] if text in NUMBERS else float(text)


def _delta(amount: str, unit: str) -> timedelta:
    n, u = _number(amount), unit.lower()[0]
    return {"m": timedelta(minutes=n), "h": timedelta(hours=n),
            "d": timedelta(days=n), "w": timedelta(weeks=n)}[u]


def _tidy(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip(" ,.;:!?-")
    return re.sub(r"\s+([,.;!?])", r"\1", text)


def _month_date(day: int, month: int, year: str | None, today: date) -> date:
    if year:
        return date(int(year), month, day)
    found = date(today.year, month, day)
    return found if found >= today else date(today.year + 1, month, day)


def _weekday(name: str, qualifier: str | None, today: date) -> date:
    index = next(i for i, d in enumerate(DAYS) if d.startswith(name[:3].lower()))
    if (qualifier or "").lower() == "next":
        return today - timedelta(days=today.weekday()) + timedelta(days=7 + index)
    return today + timedelta(days=(index - today.weekday()) % 7 or 7)


def parse_when(text: str, now: datetime | None = None) -> When | None:
    """Find a date and/or time in text. Returns None when there is none, or it is invalid."""
    now = (now or datetime.now()).replace(second=0, microsecond=0)
    try:
        return _parse(text, now)
    except (ValueError, OverflowError):
        return None


def _parse(text: str, now: datetime) -> When | None:
    today = now.date()

    def take(pattern: re.Pattern) -> re.Match | None:
        nonlocal text
        match = pattern.search(text)
        if match:
            text = text[:match.start()] + " " + text[match.end():]
        return match

    for pattern in RELATIVE:
        if m := take(pattern):
            delta = _delta(m[1], m[2]) + (_delta(m[3], m[4]) if m[3] else timedelta())
            units = {u.lower()[0] for u in (m[2], m[4]) if u}
            if units <= {"d", "w"}:
                clock = _clock(take, (today + delta), today, now)
                at = datetime.combine(today + delta, clock or time())
                return When(at, clock is not None, _tidy(text))
            return When(now + delta, True, _tidy(text))

    day: date | None = None
    tonight = False
    if m := take(ISO_DATE):
        day = date(int(m[1]), int(m[2]), int(m[3]))
    elif m := take(DAY_MONTH):
        day = _month_date(int(m[1]), _month(m[2]), m[3], today)
    elif m := take(MONTH_DAY):
        day = _month_date(int(m[2]), _month(m[1]), m[3], today)
    elif m := take(SLASH_DATE):
        day = _month_date(int(m[1]), int(m[2]), m[3], today)
    elif m := take(NAMED):
        word = m[1].lower()
        tonight = word == "tonight"
        day = today + timedelta(days={"day after tomorrow": 2, "tomorrow": 1, "next week": 7}.get(word, 0))
        text = re.sub(r"\bthe\s*$", "", text) if word.startswith("day after") else text
    elif m := take(WEEKDAY):
        day = _weekday(m[2], m[1], today)
    elif m := take(SHORT_DAY):
        day = _weekday(m[3], m[1] or m[2], today)

    clock = _clock(take, day, today, now, tonight)
    if day is None and clock is None:
        return None
    if day is None:
        at = datetime.combine(today, clock)
        if at <= now:
            at += timedelta(days=1)
    else:
        at = datetime.combine(day, clock or time())
    return When(at, clock is not None, _tidy(text))


def _month(name: str) -> int:
    return next(i for i, m in enumerate(MONTHS, 1) if m.startswith(name[:3].lower()))


def _clock(take, day: date | None, today: date, now: datetime, tonight: bool = False) -> time | None:
    if m := take(CLOCK):
        hour, minute = int(m[1]), int(m[2] or 0)
        if not 1 <= hour <= 12:
            raise ValueError("hour out of range")
        take(PART)
        return time(hour % 12 + (12 if m[3].lower().startswith("p") else 0), minute)
    if m := take(NOON):
        return time(0) if m[1].lower() == "midnight" else time(12)
    if m := take(CLOCK24):
        hour, minute, literal = int(m[1]), int(m[2]), len(m[1]) == 2 and m[1][0] == "0"
    elif m := take(BARE_HOUR):
        hour, minute, literal = int(_number(m[1])), 0, False
    else:
        if m := take(PART):
            return time(PART_TIME[m[1].lower()])
        if tonight:
            return time(20) if now.hour < 20 else (now + timedelta(hours=1)).time()
        return None
    part = take(PART)
    if literal or hour > 12 or hour == 0:
        return time(hour, minute)
    # No am/pm: use the part of day if given, else the next time it comes round.
    if part or tonight:
        pm = tonight or part[1].lower() != "morning"
        return time(hour % 12 + (12 if pm else 0), minute)
    if day in (None, today):
        for option in (hour % 12, hour % 12 + 12):
            if datetime.combine(today, time(option, minute)) > now:
                return time(option, minute)
        if day == today:
            return time(hour % 12 + 12, minute)
    return time(hour % 12 + (12 if hour == 12 or hour < 8 else 0), minute)


REPEATS = [("weekdays", re.compile(r"\b(?:every weekday|on weekdays|weekdays)\b", re.I), ""),
           ("daily", re.compile(r"\b(?:every ?day|daily)\b", re.I), ""),
           ("daily", re.compile(r"\bevery (morning|afternoon|evening|night)\b", re.I), r"\1"),
           ("weekly", re.compile(r"\bevery (" + "|".join(DAYS) + r")\b", re.I), r"\1"),
           ("weekly", re.compile(r"\b(?:every week|weekly)\b", re.I), "")]


def parse_repeat(text: str) -> tuple[str | None, str]:
    """Pull a repeat rule out of text, leaving any day or time for parse_when."""
    for name, pattern, replacement in REPEATS:
        if pattern.search(text):
            return name, pattern.sub(replacement, text, count=1)
    return None, text


def next_occurrence(due: datetime, repeat: str, after: datetime) -> datetime:
    """Next time a repeating reminder is due. Works on local clock time."""
    due = due.astimezone().replace(tzinfo=None)
    after = after.astimezone().replace(tzinfo=None)
    step = timedelta(days=7 if repeat == "weekly" else 1)
    if due <= after:  # jump close to `after` rather than looping over a long absence
        due += step * ((after - due) // step + 1)
    while repeat == "weekdays" and due.weekday() >= 5:
        due += step
    return due.astimezone()


# Displaying due values
def due_day(due: str) -> date:
    return date.fromisoformat(due) if len(due) == 10 else parse_iso(due).astimezone().date()


def is_overdue(due: str, now: datetime | None = None) -> bool:
    now = now or datetime.now().astimezone()
    return due_day(due) < now.date() if len(due) == 10 else parse_iso(due) < now


def friendly(due: str, now: datetime | None = None) -> str:
    today = (now or datetime.now()).date()
    day = due_day(due)
    gap = (day - today).days
    if gap in (-1, 0, 1):
        label = {-1: "yesterday", 0: "today", 1: "tomorrow"}[gap]
    elif 1 < gap < 7:
        label = f"{day:%A}"
    else:
        label = f"{day:%a} {day.day} {day:%b}" + (f" {day.year}" if day.year != today.year else "")
    if len(due) == 10:
        return label
    return f"{label} at {clock(parse_iso(due))}"


def clock(moment: datetime) -> str:
    return moment.astimezone().strftime("%I:%M %p").lstrip("0")
