"""Reading a calendar from its private link or an exported .ics file. Read only."""
from __future__ import annotations

import io
import re
import ssl
import urllib.error
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

from dateutil import tz
from dateutil.rrule import rruleset, rrulestr

from .checks import Item, SourceProblem
from .store import iso

LIMIT = 10_000_000  # bytes
MOST_REPEATS = 400  # of one event


def fetch(place: str) -> str:
    """The calendar's text, from an https link or a file. Problems never repeat the link, which works like a password."""
    if not re.match(r"(?:https?|webcal)://", place, re.I):
        try:
            data = Path(place).read_bytes()[:LIMIT]
        except OSError:
            raise SourceProblem("The calendar file isn't there any more. Choose it again.") from None
    else:
        url = re.sub(r"^webcal://", "https://", place.strip(), flags=re.I)
        if not url.lower().startswith("https://"):
            raise SourceProblem("The calendar link must start with https, so that nobody can read it on the way.")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Molly"}), timeout=30) as reply:
                data = reply.read(LIMIT)
        except urllib.error.HTTPError as exc:
            raise SourceProblem("The calendar link doesn't work any more. Copy a new one." if exc.code in (401, 403, 404, 410)
                                else f"The calendar's website had a problem ({exc.code}).") from None
        except (OSError, ValueError, ssl.SSLError):
            raise SourceProblem("I couldn't reach the calendar's website.") from None
    text = data.decode("utf-8-sig", "replace")
    if "BEGIN:VCALENDAR" not in text[:2000]:
        raise SourceProblem("That isn't a calendar. The link may lead to a sign-in page instead.")
    return text


def _plain(text: str) -> str:
    text = re.sub(r"\\([nN,;\\])", lambda m: "\n" if m[1] in "nN" else m[1], text)
    return re.sub(r"<[^>]+>", " ", text).strip()


def _line(text: str) -> tuple[str, dict[str, str], str]:
    m = re.match(r'([\w-]+)((?:;[\w-]+=(?:"[^"]*"|[^;:]*))*):(.*)', text, re.S)
    if not m:
        return "", {}, ""
    params = {k.upper(): v.strip('"') for k, v in re.findall(r';([\w-]+)=("[^"]*"|[^;:]*)', m[2])}
    return m[1].upper(), params, m[3]


class _Zones:
    """Time zones as the calendar defines them, else by their usual name."""

    def __init__(self, text: str):
        blocks = re.findall(r"BEGIN:VTIMEZONE.*?END:VTIMEZONE", text, re.S)
        self.known: dict[str, Any] = {}
        for block in blocks:
            try:
                own = tz.tzical(io.StringIO(block))
                self.known |= {k: own.get(k) for k in own.keys()}
            except (ValueError, AttributeError):  # the usual name may still work
                continue

    def get(self, name: str) -> Any:
        return self.known.get(name) or tz.gettz(name) or tz.tzlocal()


def _moment(value: str, params: dict[str, str], zones: _Zones) -> date | datetime:
    if params.get("VALUE") == "DATE" or len(value) == 8:
        return datetime.strptime(value[:8], "%Y%m%d").date()
    at = datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    return at.replace(tzinfo=timezone.utc if value.endswith("Z") else zones.get(params["TZID"]) if "TZID" in params else tz.tzlocal())


def stored(moment: date | datetime) -> str:
    return iso(moment) if isinstance(moment, datetime) else moment.isoformat()


def _duration(text: str) -> timedelta:
    m = re.fullmatch(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", text)
    w, d, h, mi, s = (int(x or 0) for x in m.groups()) if m else (0,) * 5
    return timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)


def events(text: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Every event between start and end, with repeats written out: uid, id, title, detail, place, link, starts, ends."""
    text = re.sub(r"\r?\n[ \t]", "", text)
    zones = _Zones(text)
    masters, moved = [], {}
    for block in re.findall(r"BEGIN:VEVENT\r?\n(.*?)END:VEVENT", text, re.S):
        block = re.sub(r"BEGIN:VALARM.*?END:VALARM\r?\n?", "", block, flags=re.S)
        event: dict[str, Any] = {"rules": [], "skip": []}
        try:
            for line in block.splitlines():
                name, params, value = _line(line)
                if name in ("DTSTART", "DTEND", "RECURRENCE-ID"):
                    event[name] = _moment(value, params, zones)
                elif name in ("EXDATE", "RDATE"):
                    event.setdefault(name, []).extend(_moment(v, params, zones) for v in value.split(",") if "/" not in v)
                elif name == "RRULE":
                    event["rules"].append(value)
                elif name in ("UID", "SUMMARY", "DESCRIPTION", "LOCATION", "URL", "STATUS", "DURATION", "CATEGORIES"):
                    event[name] = _plain(value) if name not in ("URL", "UID") else value.strip()
        except ValueError:
            continue
        if "DTSTART" not in event:
            continue
        event.setdefault("UID", f"{event.get('SUMMARY')}{event['DTSTART']}")
        if "RECURRENCE-ID" in event:
            moved[event["UID"], stored(event["RECURRENCE-ID"])] = event
        else:
            masters.append(event)

    found = []

    def add(e: dict[str, Any], at: date | datetime, id: str) -> None:
        first = e["DTSTART"]
        whole = not isinstance(first, datetime)
        length = e["DTEND"] - first if "DTEND" in e else _duration(e["DURATION"]) if "DURATION" in e else timedelta(days=1 if whole else 0)
        until = at + length
        a, b = (datetime.combine(x, time(), tz.tzlocal()) if whole else x for x in (at, until))
        if e.get("STATUS") != "CANCELLED" and a < end and (b > start or a >= start):
            found.append({"uid": e["UID"], "id": id, "title": e.get("SUMMARY") or "Untitled", "detail": e.get("DESCRIPTION", ""), "place": e.get("LOCATION", ""),
                          "link": e.get("URL", ""), "group": e.get("CATEGORIES", ""), "starts": stored(at), "ends": stored(until)})

    for e in masters:
        if not e["rules"] and "RDATE" not in e:
            add(e, e["DTSTART"], e["UID"])
            continue
        first = e["DTSTART"]
        whole = not isinstance(first, datetime)
        zone = None if whole else first.tzinfo
        # Worked out in the event's own clock time, so a 9 am class stays at 9 am when the clocks change.
        naive = datetime.combine(first, time()) if whole else first.replace(tzinfo=None)

        def local(x: date | datetime) -> datetime:
            return datetime.combine(x, time()) if not isinstance(x, datetime) else x.astimezone(zone).replace(tzinfo=None) if zone else x.replace(tzinfo=None)
        dates = rruleset()
        try:
            for rule in e["rules"]:
                if m := re.search(r"UNTIL=(\d{8}T\d{6})Z", rule):
                    last = datetime.strptime(m[1], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
                    rule = rule.replace(m[0], f"UNTIL={local(last):%Y%m%dT%H%M%S}")
                dates.rrule(rrulestr(rule, dtstart=naive))
        except (ValueError, TypeError):  # a rule that can't be read: at least show the first one
            dates.rdate(naive)
        for x in e.get("RDATE", []):
            dates.rdate(local(x))
        for x in e.get("EXDATE", []):
            dates.exdate(local(x))
        low, high = (x.astimezone(zone or tz.tzlocal()).replace(tzinfo=None) for x in (start - timedelta(days=2), end))
        for n, at in enumerate(dates.xafter(low, inc=True)):
            if at > high or n >= MOST_REPEATS:
                break
            at = at.date() if whole else at.replace(tzinfo=zone)
            if (e["UID"], stored(at)) not in moved:
                add(e, at, f"{e['UID']}|{stored(at)}")
    for (uid, at), e in moved.items():
        add(e, e["DTSTART"], f"{uid}|{at}")
    return found


def items(rows: list[dict[str, Any]], assignments: bool) -> list[Item]:
    """assignments: a course calendar, where an entry without a length is something to hand in."""
    found = []
    for e in rows:
        due = assignments and ("grad" in e["uid"].lower() or e["starts"] == e["ends"])
        found.append(Item(e["id"], "assignment" if due else "event", e["title"], "\n".join(filter(None, [e["place"], e["detail"][:500]])),
                          due=e["ends"] if due else None, starts=None if due else e["starts"], ends=None if due else e["ends"],
                          link=e["link"] if e["link"].startswith("https://") else "", group=e["group"]))
    return found
