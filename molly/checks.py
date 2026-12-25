"""Looking at outside sources on a schedule, and noticing what changed. No model is involved.

A Source returns what it can see now. This module remembers what it said last time, works out
what is new, different or gone, and tells the user about the parts worth interrupting for.
During quiet hours those are held and shown together afterwards. When a source can't be read,
the last good result stays, with the time of that check and the reason.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timedelta, timezone
from typing import Any, Callable

from .config import Config
from .control import Stopped, StopControl, Token
from .store import Store, iso, now_iso, parse_iso

log = logging.getLogger(__name__)
LONGEST_WAIT_MIN = 360  # between tries, however often a source has failed
WARN_AFTER = 3  # failures in a row before the user is told
LATE_H = 5  # how long after its time a daily job is still worth doing


class SourceProblem(Exception):
    """Why a source could not be read, in words for the user."""


@dataclass
class Item:
    id: str  # stable within its source
    kind: str  # assignment | announcement | email | event | notice
    title: str
    detail: str = ""
    due: str | None = None  # like a task's: a plain date, or an exact UTC time
    starts: str | None = None
    ends: str | None = None
    link: str = ""  # where the user can see the original
    sender: str = ""
    group: str = ""  # course, calendar or campaign
    at: str | None = None  # when the source says it appeared


@dataclass
class Change:
    what: str  # new | changed | gone
    item: dict[str, Any]  # the stored row
    fields: dict[str, tuple[Any, Any]] = field(default_factory=dict)  # name -> (before, now)


class Source:
    id = ""
    label = ""
    every_min = 60
    complete = True  # fetch() returns everything, so something missing has gone. False for sources that only show recent items
    watched = ("title", "due", "starts", "ends")

    def ready(self) -> bool:
        """Set up and switched on."""
        return False

    def fetch(self, token: Token) -> list[Item]:
        """What the source shows now. Raises SourceProblem. Call token.check() between slow steps."""
        raise NotImplementedError

    def seen(self, changes: list[Change]) -> None:
        """Called after every check that found changes, the first one included."""

    def announce(self, changes: list[Change]) -> list[tuple[str, str, str]]:
        """(title, detail, link) for each change worth a notification. Everything else just waits on its page."""
        return []


@dataclass
class Daily:
    id: str
    at: Callable[[], str]  # "08:00", or empty when off
    run: Callable[[], None]


class Checks:
    """Events: notice {title, detail, link, source}, changed."""

    def __init__(self, store: Store, config: Config, control: StopControl, emit: Callable[[str, dict[str, Any]], None]):
        self.store, self.config, self.control, self.emit = store, config, control, emit
        self.sources: dict[str, Source] = {}
        self.daily: list[Daily] = []
        self._quit = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()  # one check at a time
        self._thread = threading.Thread(target=self._loop, name="checks", daemon=True)

    def add(self, source: Source) -> None:
        self.sources[source.id] = source

    def add_daily(self, id: str, at: Callable[[], str], run: Callable[[], None]) -> None:
        self.daily.append(Daily(id, at, run))

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._quit.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(5)

    def soon(self) -> None:
        """Look for due checks now, for example after something was connected."""
        self._wake.set()

    # Schedule
    def _loop(self) -> None:
        while not self._quit.is_set():
            try:
                self.tick()
            except Stopped:
                pass
            except Exception:
                log.exception("Scheduled checks failed")
            self._wake.wait(20)
            self._wake.clear()

    def tick(self, now: datetime | None = None) -> None:
        now = now or datetime.now().astimezone()
        if self.control.stopped:
            return
        for source in list(self.sources.values()):
            if not self._quit.is_set() and source.ready() and self._due(source, now):
                self.check(source.id)
        for job in self.daily:
            if self._daily_due(job, now):
                self._save(job.id, last_try=iso(now), last_success=iso(now))  # first, so a crash can't repeat it all day
                job.run()
        if not self.quiet(now):
            self._release()

    def _due(self, source: Source, now: datetime) -> bool:
        state = self.state(source.id)
        if not state["last_try"]:
            return True
        wait = min(source.every_min * 2 ** min(state["failures"], 6), max(source.every_min, LONGEST_WAIT_MIN))
        return now >= parse_iso(state["last_try"]) + timedelta(minutes=wait)

    def _daily_due(self, job: Daily, now: datetime) -> bool:
        at = clock_time(job.at())
        if at is None:
            return False
        today = datetime.combine(now.date(), at).astimezone()
        last = self.state(job.id)["last_success"]
        return today <= now <= today + timedelta(hours=LATE_H) and (not last or parse_iso(last) < today)

    def quiet(self, now: datetime | None = None) -> bool:
        start, end = clock_time(self.config.quiet_from), clock_time(self.config.quiet_to)
        if start is None or end is None or start == end:
            return False
        at = (now or datetime.now()).time().replace(tzinfo=None)
        return start <= at < end if start < end else at >= start or at < end

    # Checking
    def state(self, id: str) -> dict[str, Any]:
        rows = self.store.query("SELECT * FROM check_state WHERE id=?", (id,))
        return rows[0] if rows else {"id": id, "last_try": None, "last_success": None, "problem": "", "failures": 0}

    def _save(self, id: str, **values: Any) -> None:
        row = {**self.state(id), **values}
        with self.store.lock:
            self.store.db.execute(f"INSERT OR REPLACE INTO check_state ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))

    def check(self, id: str) -> list[Change]:
        """Read one source now. A problem is recorded, not raised, and the last good result is kept."""
        source, token = self.sources[id], self.control.token()
        with self._lock:
            before = self.state(id)
            try:
                items = source.fetch(token)
                token.check()
            except Stopped:
                raise
            except Exception as exc:
                if not isinstance(exc, SourceProblem):
                    log.exception("Checking %s failed", id)
                failures = before["failures"] + 1
                problem = str(exc) if isinstance(exc, SourceProblem) else "Something went wrong while reading it."
                self._save(id, last_try=now_iso(), problem=problem, failures=failures)
                if failures == WARN_AFTER:
                    self.tell(id, f"I can't check {source.label}", f"{problem} {self.freshness(id)}")
                self.emit("changed", {})
                return []
            first = not before["last_success"]
            changes = self._compare(source, items)
            self._save(id, last_try=now_iso(), last_success=now_iso(), problem="", failures=0)
        if changes:
            source.seen(changes)
        if first:  # everything is new the first time, which is not news
            if items:
                self.tell(id, f"{source.label} is connected", f"I found {len(items)} item{'s' if len(items) != 1 else ''}. From now on I'll tell you what changes.")
        else:
            for title, detail, link in source.announce(changes) if changes else []:
                self.tell(id, title, detail, link)
        self.emit("changed", {})
        return changes

    def put(self, id: str, item: Item) -> None:
        """Store something Molly has just changed there herself, so that the next check doesn't report it as news."""
        self._compare(self.sources[id], [item], partial=True)

    def _compare(self, source: Source, items: list[Item], partial: bool = False) -> list[Change]:
        now, changes = now_iso(), []
        with self.store.transaction():
            known = {r["id"]: r for r in self.store.query("SELECT * FROM source_item WHERE source=?", (source.id,))}
            for item in {i.id: i for i in items}.values():
                values, old = asdict(item), known.pop(item.id, None)
                values["grp"] = values.pop("group")
                if old is None:
                    row = {"source": source.id, **values, "first_seen": now}
                    self.store.db.execute(f"INSERT INTO source_item ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
                    changes.append(Change("new", self.item(source.id, item.id)))
                    continue
                fields = {f: (old[f], values[f]) for f in source.watched if old[f] != values[f]}
                if old["gone_at"]:
                    fields["gone_at"] = (old["gone_at"], None)
                if fields:
                    history = json.loads(old["changes"]) + [{"at": now, "fields": fields}]
                    values |= {"changed_at": now, "changes": json.dumps(history[-10:]), "gone_at": None}
                self.store.db.execute(f"UPDATE source_item SET {','.join(f'{k}=?' for k in values)} WHERE source=? AND id=?",
                                      [*values.values(), source.id, item.id])
                if fields:
                    changes.append(Change("changed", self.item(source.id, item.id), fields))
            for id, old in known.items() if source.complete and not partial else ():
                if not old["gone_at"]:
                    self.store.db.execute("UPDATE source_item SET gone_at=? WHERE source=? AND id=?", (now, source.id, id))
                    changes.append(Change("gone", self.item(source.id, id)))
        return changes

    def item(self, source: str, id: str) -> dict[str, Any]:
        return self.store.query("SELECT * FROM source_item WHERE source=? AND id=?", (source, id))[0]

    def items(self, where: str = "1", *values: Any) -> list[dict[str, Any]]:
        """Items that are still there. `where` uses the columns of source_item."""
        return self.store.query(f"SELECT * FROM source_item WHERE gone_at IS NULL AND ({where}) ORDER BY due IS NULL, due, starts, first_seen DESC", values)

    def forget(self, id: str) -> None:
        """After disconnecting: drop everything that came from it. Tasks made from it stay."""
        with self._lock, self.store.transaction():
            for table, column in (("source_item", "source"), ("check_state", "id"), ("notice", "source")):
                self.store.db.execute(f"DELETE FROM {table} WHERE {column}=?", (id,))

    def freshness(self, id: str) -> str:
        """How current a source is, for any answer built on it."""
        from .when import friendly
        state = self.state(id)
        when = f"The last successful check was {friendly(state['last_success'])}." if state["last_success"] else "It has never been checked successfully."
        return f"{when} {'The latest try failed: ' + state['problem'] if state['problem'] else ''}".strip()

    # Telling the user
    def tell(self, source: str, title: str, detail: str = "", link: str = "") -> None:
        with self.store.lock:
            self.store.db.execute("INSERT INTO notice (id, created_at, source, title, detail, link) VALUES (?,?,?,?,?,?)",
                                  (str(uuid.uuid4()), now_iso(), source, title, detail, link))
        if not self.quiet():
            self._release()

    def _release(self) -> None:
        with self.store.transaction():
            waiting = self.store.query("SELECT * FROM notice WHERE shown_at IS NULL ORDER BY created_at")
            self.store.db.execute("UPDATE notice SET shown_at=? WHERE shown_at IS NULL", (now_iso(),))
        if len(waiting) > 3:  # a burst, usually after quiet hours, is one notification
            self.emit("notice_item", {"title": f"{len(waiting)} things changed", "detail": "; ".join(n["title"] for n in waiting)[:240], "link": "", "source": ""})
        else:
            for n in waiting:
                self.emit("notice_item", {k: n[k] for k in ("title", "detail", "link", "source")})

    def notices(self, since: datetime | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return self.store.query("SELECT * FROM notice WHERE created_at>=? ORDER BY created_at DESC LIMIT ?",
                                (iso(since) if since else "", limit))


def clock_time(text: str) -> time | None:
    try:
        return time.fromisoformat(text) if text else None
    except ValueError:
        return None
