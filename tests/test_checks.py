"""Scheduled checks, quiet hours, sign-in storage and approvals, with made-up sources."""
import threading
import uuid
from datetime import datetime, timedelta

import pytest

from molly import secrets
from molly.checks import Checks, Item, Source, SourceProblem
from molly.config import Config
from molly.control import StopControl
from molly.store import Store, iso, parse_iso
from molly.tools import Actions, Tool, ToolError


class Portal(Source):
    id, label, every_min = "portal", "The portal", 60

    def __init__(self, *items):
        self.items, self.problem, self.reads = list(items), "", 0

    def ready(self):
        return True

    def fetch(self, token):
        self.reads += 1
        if self.problem:
            raise SourceProblem(self.problem)
        return self.items

    def announce(self, changes):
        return [(f"{c.what}: {c.item['title']}", f"{c.fields}", c.item["link"]) for c in changes]


@pytest.fixture
def setup(tmp_path):
    store, events = Store(tmp_path / "m.db"), []
    checks = Checks(store, Config(quiet_from="", quiet_to=""), StopControl(), lambda n, d: events.append((n, d)))
    portal = Portal(Item("1", "assignment", "Essay", due="2027-01-10", link="https://portal.example/1"), Item("2", "assignment", "Lab"))
    checks.add(portal)
    yield checks, portal, lambda: [d["title"] for n, d in events if n == "notice_item"]
    store.close()


def test_new_changed_and_gone_items_are_noticed(setup):
    checks, portal, told = setup
    checks.check("portal")
    assert told() == ["The portal is connected"]  # the first look is not news
    portal.items = [Item("1", "assignment", "Essay", due="2027-01-12", link="https://portal.example/1"), Item("3", "assignment", "Quiz")]
    changes = {c.item["id"]: c for c in checks.check("portal")}
    assert {k: c.what for k, c in changes.items()} == {"1": "changed", "3": "new", "2": "gone"}
    assert changes["1"].fields == {"due": ("2027-01-10", "2027-01-12")}
    assert set(told()[1:]) == {"changed: Essay", "new: Quiz", "gone: Lab"}
    assert not checks.check("portal")
    assert [i["title"] for i in checks.items("kind='assignment'")] == ["Essay", "Quiz"]
    portal.items.append(Item("2", "assignment", "Lab"))
    assert checks.check("portal")[0].fields.keys() == {"gone_at"}


def test_a_failed_check_keeps_the_last_good_result(setup):
    checks, portal, told = setup
    checks.check("portal")
    good = checks.state("portal")["last_success"]
    portal.problem = "The portal asked you to sign in again."
    for _ in range(4):
        checks.check("portal")
    state = checks.state("portal")
    assert state["last_success"] == good and state["failures"] == 4 and len(checks.items()) == 2
    assert told().count("I can't check The portal") == 1
    assert "sign in again" in checks.freshness("portal") and "last successful check was today" in checks.freshness("portal")
    portal.problem = ""
    checks.check("portal")
    assert checks.state("portal")["problem"] == ""


def test_schedule_backs_off_and_respects_stop(setup):
    checks, portal, _ = setup
    now = datetime.now().astimezone()
    checks.tick(now)
    checks.tick(now + timedelta(minutes=59))
    assert portal.reads == 1
    portal.problem = "Down."
    checks.tick(now + timedelta(minutes=61))
    assert portal.reads == 2
    later = parse_iso(checks.state("portal")["last_try"])
    checks.tick(later + timedelta(minutes=100))  # one failure doubles the wait
    assert portal.reads == 2
    checks.control.stop()
    checks.tick(later + timedelta(days=1))
    assert portal.reads == 2


def test_quiet_hours_hold_notices_and_show_them_together(setup):
    checks, portal, told = setup
    checks.config.quiet_from, checks.config.quiet_to = "22:00", "07:00"
    assert checks.quiet(datetime(2027, 1, 1, 23)) and checks.quiet(datetime(2027, 1, 1, 6, 59)) and not checks.quiet(datetime(2027, 1, 1, 7))
    checks.sources.clear()
    checks.quiet = lambda now=None: True
    for i in range(5):
        checks.tell("portal", f"Thing {i}")
    assert told() == []
    checks.quiet = lambda now=None: False
    checks.tick()
    assert told()[0] == "5 things changed" and len(checks.notices()) >= 5


def test_daily_jobs_run_once_and_not_very_late(setup):
    checks, _, _ = setup
    ran, day = [], datetime(2027, 1, 4).astimezone()
    checks.add_daily("briefing", lambda: "08:00", lambda: ran.append(1))
    for hour, count in ((7, 0), (8, 1), (9, 1), (24 + 14, 1), (48 + 10, 2)):  # at 14:00 it is too late to be a morning briefing
        checks.tick(day + timedelta(hours=hour))
        assert len(ran) == count, hour


def test_forgetting_a_source(setup):
    checks, _, _ = setup
    checks.check("portal")
    checks.forget("portal")
    assert not checks.items() and not checks.notices() and not checks.state("portal")["last_success"]


def test_secrets_round_trip():
    name = f"test-{uuid.uuid4()}"
    assert secrets.load(name) is None
    try:
        secrets.save(name, "pässword \u2713")
        assert secrets.load(name) == "pässword \u2713"
        with pytest.raises(ValueError):
            secrets.save(name, "x" * 3000)
    finally:
        secrets.delete(name)
    assert secrets.load(name) is None


@pytest.fixture
def spending(tmp_path):
    store, spent = Store(tmp_path / "a.db"), []

    def run(source, campaign, amount):
        spent.append((campaign, amount))
        return f"{campaign} now spends {amount} a day."

    def preview(campaign, amount):
        if not amount.isdigit():
            raise ToolError("Say the new daily amount.")
        return f"Change {campaign} to {amount} a day."
    actions = Actions(store, StopControl(), [Tool("set_budget", "", run, {"campaign": "", "amount": ""}, ("campaign", "amount"), needs_approval=True, preview=preview)])
    yield actions, spent, store
    store.close()


def test_spending_waits_for_approval_and_runs_once(spending):
    actions, spent, store = spending
    ok, message = actions.run("set_budget", {"campaign": "Launch", "amount": "50"}, None, "typed")
    assert not ok and "nothing has changed yet: Change Launch to 50 a day." in message and not spent
    actions.run("set_budget", {"campaign": "Launch", "amount": "50"}, None, "typed")
    assert len(actions.pending()) == 1  # asking twice is still one request
    id = actions.pending()[0]["id"]
    results = []
    clicks = [threading.Thread(target=lambda: results.append(actions.decide(id, True)[0])) for _ in range(5)]
    [c.start() for c in clicks], [c.join() for c in clicks]
    assert spent == [("Launch", "50")] and sorted(results) == [False] * 4 + [True]


def test_declined_expired_and_invalid_requests_do_nothing(spending):
    actions, spent, store = spending
    assert actions.run("set_budget", {"campaign": "A", "amount": "lots"}, None, "typed") == (False, "Say the new daily amount.")
    actions.run("set_budget", {"campaign": "A", "amount": "5"}, None, "typed")
    assert actions.decide(actions.pending()[0]["id"], False)[1] == "Declined. Nothing was changed."
    actions.run("set_budget", {"campaign": "B", "amount": "5"}, None, "typed")
    id = actions.pending()[0]["id"]
    with store.lock:
        store.db.execute("UPDATE approval SET expires_at=?", (iso(datetime.now().astimezone() - timedelta(minutes=1)),))
    assert "expired" in actions.decide(id, True)[1] and not spent and not actions.pending()
