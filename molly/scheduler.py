"""Fires local reminders. Reminders missed while closed or stopped fire late, once."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .control import StopControl
from .store import Store, iso, now_iso, parse_iso
from .when import next_occurrence

log = logging.getLogger(__name__)
PHONE_FIRST_S = 20


class Scheduler(threading.Thread):
    def __init__(self, store: Store, control: StopControl, on_fire: Callable[[dict[str, Any], bool], None],
                 leave_to_phone: Callable[[], bool] = lambda: False):
        super().__init__(name="scheduler", daemon=True)
        self.store, self.control, self.on_fire = store, control, on_fire
        self.leave_to_phone = leave_to_phone
        self._quit = threading.Event()

    def run(self) -> None:
        while not self._quit.wait(1.0):
            try:
                self.tick()
            except Exception:
                log.exception("Reminder check failed")

    def close(self) -> None:
        self._quit.set()
        if self.is_alive():
            self.join(3)

    def tick(self) -> int:
        fired = 0
        # A phone in touch with us reminds first and says so. Waiting briefly avoids reminding twice.
        latest = iso(datetime.now(timezone.utc) - timedelta(seconds=PHONE_FIRST_S)) if self.leave_to_phone() else now_iso()
        due = self.store.query("SELECT id FROM reminder WHERE deleted_at IS NULL "
                               "AND status='pending' AND due_at<=? ORDER BY due_at", (latest,))
        for row in due:
            if self.control.stopped or self._quit.is_set():
                break
            reminder, now = None, datetime.now(timezone.utc)
            with self.store.transaction():  # re-read: it may have just been cancelled
                current = self.store.get("reminder", row["id"])
                if current["deleted_at"] or current["status"] != "pending" or current["due_at"] > iso(now):
                    continue
                reminder, late = current, (now - parse_iso(current["due_at"])).total_seconds() > 120
                if current["repeat"]:
                    change = {"due_at": iso(next_occurrence(parse_iso(current["due_at"]), current["repeat"], now))}
                else:
                    change = {"status": "fired"}
                self.store.update("reminder", current["id"], fired_at=iso(now), **change)
                self.store.log("reminder", f"Reminded you: {current['text']}",
                               {"due_at": current["due_at"], "late": late})
            self.on_fire(reminder, late)
            fired += 1
        return fired
