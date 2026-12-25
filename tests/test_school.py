"""School answers from made-up calendars, emails and a pretend Google."""
import http.server
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace as Obj

import pytest

from molly import google, ics, mail, secrets
from molly.checks import Checks, SourceProblem
from molly.config import Config
from molly.control import StopControl
from molly.school import School, to_item
from molly.store import Store, iso, parse_iso
from molly.tools import ToolError

SG = timezone(timedelta(hours=8))


def day(n):
    return date.today() + timedelta(days=n)


def stamp(at):
    return at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def at(n, hour, minute=0):
    return datetime.combine(day(n), time(hour, minute)).astimezone()


def calendar(*events):
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + "".join(f"BEGIN:VEVENT\r\n{e}\r\nEND:VEVENT\r\n" for e in events) + "END:VCALENDAR\r\n"


def due(uid, title, when):
    return f"UID:GradableItem-{uid}\r\nSUMMARY:{title}\r\nDTSTART:{stamp(when)}\r\nDTEND:{stamp(when)}"


def event(uid, title, start, end):
    return f"UID:{uid}\r\nSUMMARY:{title}\r\nDTSTART:{stamp(start)}\r\nDTEND:{stamp(end)}"


@pytest.fixture
def s(tmp_path, monkeypatch):
    kept = {}
    monkeypatch.setattr(secrets, "load", kept.get)
    monkeypatch.setattr(secrets, "save", kept.__setitem__)
    monkeypatch.setattr(secrets, "delete", lambda name: kept.pop(name, None))
    store, told = Store(tmp_path / "m.db"), []
    control = StopControl()
    school = School(store, Config(quiet_from="", quiet_to=""), Checks(store, Config(quiet_from="", quiet_to=""), control, lambda n, d: n == "notice_item" and told.append(d["title"])))
    school.told, school.tmp = told, tmp_path

    def connect(id, *events):
        (tmp_path / f"{id}.ics").write_text(calendar(*events), encoding="utf-8", newline="")
        if not kept.get(f"calendar-{id}"):
            school.connect_calendar(id, str(tmp_path / f"{id}.ics"))
        return school.checks.check(id)
    school.connect = connect
    yield school
    store.close()


# Calendars
def test_repeating_classes_keep_their_clock_time_and_honour_exceptions():
    text = calendar(
        "UID:c\r\nSUMMARY:Studio\\, level 2\r\nDTSTART;TZID=America/New_York:20270301T090000\r\nDTEND;TZID=America/New_York:20270301T100000\r\n"
        "RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20270329T130000Z\r\nEXDATE;TZID=America/New_York:20270308T090000",
        "UID:c\r\nRECURRENCE-ID;TZID=America/New_York:20270322T090000\r\nSUMMARY:Studio moved\r\nDTSTART;TZID=America/New_York:20270323T110000\r\n"
        "DTEND;TZID=America/New_York:20270323T120000",
        "UID:h\r\nSUMMARY:Holiday\r\nDTSTART;VALUE=DATE:20270310\r\nDESCRIPTION:A long li\r\n ne",
        "UID:x\r\nSUMMARY:Off\r\nSTATUS:CANCELLED\r\nDTSTART:20270311T000000Z")
    got = {e["starts"]: e for e in ics.events(text, datetime(2027, 2, 1, tzinfo=timezone.utc), datetime(2027, 5, 1, tzinfo=timezone.utc))}
    assert sorted(got) == ["2027-03-01T14:00:00.000Z", "2027-03-10", "2027-03-15T13:00:00.000Z", "2027-03-23T15:00:00.000Z", "2027-03-29T13:00:00.000Z"]  # summer time from 14 March
    assert got["2027-03-01T14:00:00.000Z"]["title"] == "Studio, level 2" and got["2027-03-10"]["detail"] == "A long line"


def test_a_calendars_own_time_zone_is_used():
    text = calendar("UID:1\r\nSUMMARY:Class\r\nDTSTART;TZID=Campus:20270105T090000\r\nDTEND;TZID=Campus:20270105T100000").replace(
        "BEGIN:VEVENT", "BEGIN:VTIMEZONE\r\nTZID:Campus\r\nBEGIN:STANDARD\r\nDTSTART:19700101T000000\r\nTZOFFSETFROM:+0800\r\nTZOFFSETTO:+0800\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\nBEGIN:VEVENT", 1)
    got = ics.events(text, datetime(2027, 1, 1, tzinfo=SG), datetime(2027, 2, 1, tzinfo=SG))
    assert got[0]["starts"] == "2027-01-05T01:00:00.000Z"


@pytest.mark.parametrize("place, says", [("http://example.edu/private-token", "https"), ("C:/nowhere/private-token.ics", "isn't there")])
def test_a_bad_calendar_link_is_explained_without_repeating_it(place, says):
    with pytest.raises(SourceProblem, match=says) as problem:
        ics.fetch(place)
    assert "private-token" not in str(problem.value)


# Assignments
def test_assignments_become_tasks_and_follow_the_deadline(s):
    s.connect("edimension", due(1, "Lab report", at(2, 17)), due(2, "Old quiz", at(-3, 9)))
    task, = s.store.tasks()
    assert (task["title"], task["source"], parse_iso(task["due"])) == ("Lab report", "edimension", at(2, 17))
    assert s.told == ["eDimension is connected"]
    s.connect("edimension", due(1, "Lab report", at(4, 17)), due(3, "Essay", at(5, 23, 59)))
    assert {t["title"]: parse_iso(t["due"]) for t in s.store.tasks()} == {"Lab report": at(4, 17), "Essay": at(5, 23, 59)}
    assert set(s.told[1:]) == {"Deadline changed: Lab report", "New assignment: Essay"}
    changes = s.deadline_changes("typed")
    assert "Lab report: It was" in changes and "eDimension was checked" in changes
    assert "Lab report" in s.new_assignments("typed") and "Old quiz" not in s.new_assignments("typed")


def test_finished_or_deleted_assignments_do_not_come_back(s):
    s.connect("edimension", due(1, "Lab", at(2, 17)), due(2, "Essay", at(3, 17)))
    lab, essay = s.store.tasks()
    s.store.set_task_done(lab["id"], True)
    s.store.delete("task", essay["id"])
    s.connect("edimension", due(1, "Lab", at(3, 17)), due(2, "Essay", at(4, 17)))
    assert not s.store.tasks()


def test_a_withdrawn_assignment_is_told_and_its_task_kept(s):
    s.connect("edimension", due(1, "Lab", at(2, 17)))
    s.connect("edimension")
    assert s.told[-1] == "Lab is no longer on eDimension" and len(s.store.tasks()) == 1
    assert "no longer listed" in s.deadline_changes("typed")


def test_what_is_due_says_how_current_it_is(s):
    assert "only from your own tasks" in s.whats_due("typed", "this week")
    s.store.create("task", title="Own thing", due=day(0).isoformat())
    s.store.create("task", title="Late thing", due=day(-2).isoformat())
    s.connect("edimension", due(1, "Lab", at(40, 17)))
    said = s.whats_due("typed", "this week")
    assert "Overdue:\n- Late thing" in said and "- Own thing (due today)" in said and "next one is Lab" in said and "eDimension was checked today" in said
    (s.tmp / "edimension.ics").write_text("<html>Sign in</html>")
    s.checks.check("edimension")
    said = s.whats_due("typed", "today")
    assert "last successful check" in said and "sign-in page" in said and len(s.store.tasks()) == 3


# Email
def message(subject, text, sender="prof@school.edu.sg"):
    return mail.Mail(subject, datetime(2027, 1, 4, 9), "Prof Lim", sender, subject, text)


def test_dates_in_emails_are_kept_as_days_with_the_exact_words():
    item = to_item(message("Project 1", "Hi all. The deadline is extended to Friday 5pm. Please submit online."))
    assert (item.kind, item.due) == ("announcement", "2027-01-08") and "deadline is extended to Friday 5pm" in item.detail
    assert to_item(message("Lunch talk", "Come along on Friday")).kind == "email"
    assert to_item(message("Lunch talk", "Come along on Friday")).due is None
    assert to_item(message("Submission", "Work due 3 January was fine")).due is None  # last year's date, or a year away


def test_only_school_mail_is_wanted():
    domains = mail.domains_for("me@mymail.school.edu.sg")
    assert domains == ["school.edu.sg"]
    assert mail.wanted("a@mymail.school.edu.sg", domains) and mail.wanted("no-reply@blackboard.com", domains)
    assert not mail.wanted("a@notschool.edu.sg", domains) and not mail.wanted("shop@example.com", domains)
    assert mail.domains_for("me@gmail.com") == [] and mail.domains_for("me@gmail.com", "school.edu") == ["school.edu"]


class Box:
    """A pretend mail server. Anything that could change the mailbox isn't here, so it would fail."""
    def __init__(self, *args, **kw): ...
    def __enter__(self): return self
    def __exit__(self, *a): ...

    def login(self, address, password):
        if password != "right":
            raise mail.imaplib.IMAP4.error("no")

    def select(self, box, readonly):
        assert readonly

    MAIL = {b"1": b"From: Prof <prof@school.edu>\r\nSubject: =?utf-8?q?Quiz_=C3=A9?=\r\nMessage-ID: <1@x>\r\nDate: Mon, 4 Jan 2027 09:00:00 +0800\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
                  b"<style>p{}</style><p>Quiz is due&nbsp;Friday</p>",
            b"2": b"From: Shop <ads@shop.example>\r\nSubject: Sale\r\n\r\nBuy"}

    def uid(self, command, number, what):
        if command == "SEARCH":
            return "OK", [b"1 2"]
        assert "PEEK" in what
        return "OK", [(b"", self.MAIL[number]), b")"]


def test_reading_a_mailbox_changes_nothing_and_keeps_only_school_mail(monkeypatch):
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", Box)
    token = StopControl().token()
    got, = mail.imap("mail.example", "me", "right", ["school.edu"], token)
    assert got.subject == "Quiz é" and got.text == "Quiz is due Friday" and got.address == "prof@school.edu"
    with pytest.raises(SourceProblem, match="refused"):
        mail.imap("mail.example", "me", "wrong", ["school.edu"], token)


def test_reading_outlook():
    now = datetime.now()
    rows = [Obj(Class=43, SenderEmailAddress="/o=x", SenderEmailType="EX", Sender=Obj(GetExchangeUser=lambda: Obj(PrimarySmtpAddress="prof@school.edu")), SenderName="Prof",
                EntryID="A", ReceivedTime=now, Subject="Exam venue", Body="Room  2"),
            Obj(Class=43, SenderEmailAddress="ads@shop.example", SenderEmailType="SMTP"), Obj(Class=53)]

    class Rows:
        def Restrict(self, query):
            assert "datereceived" in query
            return self

        def Sort(self, *a): ...

        def GetFirst(self):
            self.left = iter(rows)
            return self.GetNext()

        def GetNext(self):
            return next(self.left, None)
    inbox = Obj(Items=Rows())
    account = Obj(SmtpAddress="Me@school.edu", DeliveryStore=Obj(GetDefaultFolder=lambda n: inbox))
    app = Obj(GetNamespace=lambda n: Obj(Accounts=Obj(Count=1, Item=lambda i: account), GetDefaultFolder=lambda n: inbox))
    got, = mail.outlook("me@school.edu", ["school.edu"], StopControl().token(), app)
    assert (got.address, got.subject, got.text) == ("prof@school.edu", "Exam venue", "Room 2")
    with pytest.raises(SourceProblem, match="doesn't have the account"):
        mail.outlook("other@school.edu", ["school.edu"], StopControl().token(), app)


def test_announcements_and_the_briefing(s, monkeypatch):
    s.config.school_email, s.config.school_address = "outlook", "me@school.edu.sg"
    now = datetime.now()
    inbox = []
    monkeypatch.setattr(mail, "outlook", lambda *a: list(inbox))
    s.checks.check("email")
    inbox.append(mail.Mail("1", now, "Prof Lim", "prof@school.edu.sg", "Project 2", "Submission is due tomorrow at noon."))
    s.checks.check("email")
    assert s.told == ["Project 2"]
    assert "Project 2, from Prof Lim" in s.announcements("typed") and "mentions tomorrow" in s.announcements("typed")
    assert "check the original" in s.whats_due("typed", "tomorrow") and not s.store.tasks()
    s.store.create("task", title="Essay", due=day(0).isoformat())
    said = s.briefing(["Ads: nothing new"])
    assert "Since last night:\n- Project 2" in said and "Ads: nothing new" in said and "make it **Essay**" in said
    s.store.set_task_done(s.store.tasks()[0]["id"], True)
    assert "You finished 1 thing today:\n- Essay" in s.review()


# Calendar answers
def test_free_time_and_what_to_work_on(s):
    with pytest.raises(ToolError, match="No calendar"):
        s.free_time("typed", "tomorrow")
    s.connect("calendar", event("a", "Studio", at(1, 10), at(1, 12)), event("b", "Lab", at(1, 11), at(1, 13)), event("c", "Dinner", at(1, 21, 30), at(1, 23)),
              f"UID:d\r\nSUMMARY:Birthday\r\nDTSTART;VALUE=DATE:{day(1):%Y%m%d}")
    assert "9:00 AM to 10:00 AM; 1:00 PM to 9:30 PM" in s.free_time("typed", "tomorrow")
    agenda = s.agenda("typed", "tomorrow")
    assert "Studio (10:00 AM to 12:00 PM)" in agenda and "Birthday (all day)" in agenda and "Google Calendar was checked" in agenda
    s.store.create("task", title="Later", due=day(5).isoformat())
    s.store.create("task", title="Sooner", due=day(1).isoformat())
    assert s.work_on().startswith("Start with **Sooner**, which is due tomorrow.")


@pytest.fixture
def cloud(monkeypatch):
    """A pretend Google: sign-in, and a calendar that remembers."""
    seen = []

    class Site(http.server.BaseHTTPRequestHandler):
        def _go(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            seen.append((self.command, self.path, self.headers.get("Authorization"), body))
            if self.path == "/token":
                form = dict(urllib.parse.parse_qsl(body))
                if form.get("refresh_token") == "ended":
                    return self._say(400, {"error": "invalid_grant"})
                return self._say(200, {"access_token": "access", "expires_in": 3600, "refresh_token": "refresh", "scope": google.SCOPE})
            if self.command == "GET":
                return self._say(200, {"items": [{"id": "e1", "summary": "Studio", "start": {"dateTime": at(1, 10).isoformat()}, "end": {"dateTime": at(1, 12).isoformat()}}]})
            return self._say(200, {"id": "e1" if self.command == "PATCH" else "e2", "summary": "Studio" if self.command == "PATCH" else json.loads(body)["summary"],
                                   "start": json.loads(body)["start"], "end": json.loads(body)["end"]})
        do_GET = do_POST = do_PATCH = _go

        def _say(self, code, data):
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def log_message(self, *a): ...
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(google, "TOKEN", base + "/token")
    monkeypatch.setattr(google, "API", base + "/events")
    yield seen
    server.shutdown()


def signed_in(s):
    client = s.tmp / "client.json"
    client.write_text(json.dumps({"installed": {"client_id": "id", "client_secret": "shh"}}))

    def browser(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        assert q["code_challenge_method"] == "S256" and q["scope"] == google.SCOPE
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"{q['redirect_uri']}/?code=evil&state=wrong", timeout=5)
        urllib.request.urlopen(f"{q['redirect_uri']}/?code=good&state={q['state']}", timeout=5)
    s.google.sign_in(str(client), lambda url: threading.Thread(target=browser, args=(url,), daemon=True).start())


def test_google_sign_in_adding_and_moving(s, cloud):
    with pytest.raises(ToolError, match="Sign in to Google"):
        s.add_event("typed", "Lunch", "tomorrow at 1pm")
    signed_in(s)
    assert "code=good" in cloud[0][3] and "evil" not in str(cloud)
    s.checks.check("calendar")
    with pytest.raises(ToolError, match="clashes with Studio"):
        s.add_event("typed", "Lunch", "tomorrow at 11am")
    assert "Added to your calendar: Lunch (tomorrow, 1:00 PM to 1:30 PM)" == s.add_event("typed", "Lunch", "tomorrow at 1pm", "30 minutes")
    assert "Lunch" in s.agenda("typed", "tomorrow")
    with pytest.raises(ToolError, match="clash with Lunch"):
        s.move_event("typed", "studio", "tomorrow at 12pm")
    assert s.move_event("typed", "studio", "tomorrow at 3pm") == "Moved: Studio (tomorrow, 3:00 PM to 5:00 PM)"
    assert len(s.told) == 1  # her own changes aren't news
    s.store.create("task", title="Physics essay", due=day(2).isoformat())
    assert "added to your calendar: Work on Physics essay" in s.plan_study("typed", "physics essay")
    writes = [c for c in cloud if c[0] in ("POST", "PATCH") and c[1] != "/token"]
    assert len(writes) == 3 and all(c[2] == "Bearer access" for c in writes)


def test_an_ended_google_sign_in_says_so(s, cloud):
    secrets.save("google", json.dumps({"id": "i", "secret": "s", "refresh": "ended"}))
    s.checks.check("calendar")
    assert "Sign in again" in s.checks.state("calendar")["problem"]


def test_disconnecting_forgets_the_link_and_what_came_from_it(s):
    s.connect("edimension", due(1, "Lab", at(2, 17)))
    s.disconnect("edimension")
    assert not s.connected() and not s.checks.items() and secrets.load("calendar-edimension") is None and len(s.store.tasks()) == 1


# Understanding
@pytest.mark.parametrize("text, tool, args", [
    ("What is due this week", "whats_due", {"period": "this week"}), ("what's due tomorrow", "whats_due", {"period": "tomorrow"}), ("Do I have anything due today", "whats_due", {"period": "today"}),
    ("what assignments are due next week", "whats_due", {"period": "next week"}), ("Did any deadline change", "deadline_changes", {}), ("have any deadlines changed", "deadline_changes", {}),
    ("What new assignments were added", "new_assignments", {}), ("What should I work on today", "work_on", {}), ("Which projects are unfinished", "unfinished", {}),
    ("any new school announcements", "announcements", {}), ("when am I free tomorrow", "free_time", {"day": "tomorrow"}), ("what classes do I have on friday", "agenda", {"day": "friday"}),
    ("schedule a study session for physics", "plan_study", {"subject": "physics"})])
def test_school_questions_are_answered_without_the_model(s, text, tool, args):
    route = s.route(text)
    assert route and (route.tool, route.args) == (tool, args)


@pytest.mark.parametrize("text", ["what is due diligence", "what classes do I need for a javascript button", "my friend is upset, what should I do", "is rent due to inflation rising", "what should I do",
                                  "add a task to finish my assignment by Friday"])
def test_other_questions_are_left_alone(s, text):
    assert s.route(text) is None
