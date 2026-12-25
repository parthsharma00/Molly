"""Whole conversations through the real routing, state and tools. The model is scripted, the Claude history is made up,
and tests/fake_claude.py stands in for the claude command. Each test checks the reply and what was really stored."""
import json
import os
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from molly import names
from molly.assistant import Assistant, claims_action
from molly.claude_code import clean_environment
from molly.config import Config
from molly.store import Store, iso
from molly.tools import users_time
from test_core import FakeModel, FakeVoice, call, wait

FAKE = [sys.executable, str(Path(__file__).parent / "fake_claude.py")]


def session(folder, id, title, turns, project="C:\\Work\\Bakery site", hours_ago=1, extra=()):
    path = folder / "projects" / "C--Work" / f"{id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    at = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    lines = [{"type": "custom-title", "customTitle": title, "sessionId": id}] if title else []
    for i, (role, text) in enumerate(turns):
        lines.append({"type": role, "cwd": project, "sessionId": id, "timestamp": iso(at + timedelta(seconds=i)),
                      "message": {"role": role, "content": text if role == "user" else [{"type": "text", "text": text}]}})
    path.write_text("\n".join(json.dumps(x) for x in [*lines, *extra]) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def talk(tmp_path, monkeypatch):
    folder = tmp_path / "claude"
    session(folder, "aaaa", "Bakery landing page", [("user", "Build a landing page for the bakery"), ("assistant", "The page is ready with a sourdough banner.")])
    session(folder, "bbbb", "Fix login bug", [("user", "Login fails on Safari"), ("assistant", "The cookie flag was wrong.")], "C:\\Work\\Shop", 5)
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log.jsonl"))
    monkeypatch.setenv("MOLLY_DATA", str(tmp_path / "data"))
    made = []

    class Talk:
        def __init__(self, *steps, on=False, work=False):
            config = Config(claude_history=on or work, claude_work=work, claude_folder=str(tmp_path / "new"))
            self.a = Assistant(Store(tmp_path / "m.db"), config, lambda *e: None, FakeVoice(), FakeModel(*steps))
            self.a.claude._command, self.a.claude.history.folder = FAKE, lambda: folder
            self.a.start()
            self.folder, self.store, self.config = folder, self.a.store, config
            made.append(self)

        def __call__(self, text):
            answered = lambda: self.store.query("SELECT COUNT(*) n FROM turn")[0]["n"]
            before = answered()
            assert self.a.submit(text)
            assert wait(lambda: answered() > before), f"no reply to {text!r}"
            return [m["text"] for m in self.store.messages(self.a.conversation_id) if m["source"] == "molly"][-1]

        def turn(self, text):
            rows = self.store.query("SELECT t.* FROM turn t JOIN message m ON m.id=t.message_id WHERE m.text=? ORDER BY t.created_at DESC", (text,))
            return rows[0] if rows else None

        @property
        def state(self):
            return self.store.conversation_state(self.a.conversation_id)

        def log(self):
            path = tmp_path / "log.jsonl"
            return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

        def close(self):
            made.remove(self)
            self.a.close()
            self.store.close()

    yield Talk
    for t in list(made):
        t.close()


# The conversation that failed
def test_the_reported_conversation_before_connecting(talk):
    t = talk()
    first = t("Can you see my cloud code sessions yet?")
    assert "list and search your Claude Code sessions" in first and "isn't connected" in first
    second = t("Cloud code, cloud code.")
    third = t("Not cloud, C-L-A-U-D-E.")
    assert second.startswith("Yes, Claude Code.") and third.startswith("Got it, Claude Code.") and len({first, second, third}) == 3
    assert t.turn("Cloud code, cloud code.")["kind"] == "clarification"
    assert t.turn("Not cloud, C-L-A-U-D-E.")["kind"] == "correction"
    assert t.state["current_topic"] == "claude_code" and t.state["pending_action"] == "connect_claude_code"
    assert t.state["corrections"]["cloud code"] == "claude_code"
    listing = t("yes please")
    assert "Bakery landing page" in listing and "Fix login bug" in listing and t.config.claude_history
    assert not t.a.llm.seen  # none of this needed the model


def test_the_reported_conversation_once_connected(talk):
    t = talk(on=True)
    for text in ("Can you see my cloud code sessions yet?", "Cloud code, cloud code.", "Not cloud, C-L-A-U-D-E."):
        assert "I can see 2 Claude Code sessions" in t(text)
        assert t.turn(text)["action"] == "list_claude_sessions" and t.turn(text)["ok"] == 1
    assert [i["id"] for i in t.state["items"]] == ["aaaa", "bbbb"]


def test_correction_of_a_first_message_that_was_not_understood(talk):
    t = talk({"content": "Which service do you mean?"}, on=True)
    t("Can you check the cloud thing?")
    assert "Bakery landing page" in t("No, I meant C L A U D E code")


# Names
@pytest.mark.parametrize("text, app", [
    ("cloud code", "claude_code"), ("Claud code sessions", "claude_code"), ("clawed code", "claude_code"), ("my claude-code runs", "claude_code"),
    ("ask claude", "claude"), ("C-L-A-U-D-E", "claude"), ("C. L. A. U. D. E.", "claude"), ("check e dimension", "edimension"),
    ("any news on eDimention", "edimension"), ("open my portal", "myportal"), ("how are my meta adds doing", "meta_ads"),
    ("what's app messages", "whatsapp"), ("tele gram", "telegram"),
])
def test_misheard_names(text, app):
    assert names.find(names.join_spelling(text)).app.id == app


@pytest.mark.parametrize("text", [
    "what is cloud computing", "is my photo in the cloud", "compare cloud storage prices", "how do clouds form", "google cloud code",
    "what's up", "the telegraph was invented when", "a new dimension of learning", "it's cloudy", "U.S.A. facts", "plan A or B",
])
def test_ordinary_words_are_left_alone(text):
    assert names.find(names.join_spelling(text), "claude_code") is None


def test_real_cloud_questions_reach_the_model_unchanged(talk):
    t = talk({"content": "Renting computers over the internet."}, on=True)
    t("show my claude code sessions")
    t("what is cloud computing?")
    assert t.a.llm.seen[0][-1]["content"] == "what is cloud computing"
    assert t.state["current_topic"] is None


def test_one_question_when_two_meanings_are_plausible(talk):
    t = talk({"content": "Your cloud sessions are virtual machines."}, on=True)
    assert t("show my cloud sessions") == "Do you mean your Claude Code sessions, or something in the cloud?"
    assert "Bakery landing page" in t("Claude")
    t.a.new_conversation()
    t("show my cloud sessions")
    t("the second one")
    assert "not Claude" in t.a.llm.seen[0][-1]["content"]


# Tasks
def test_task_is_asked_for_then_corrected(talk):
    t = talk()
    assert "What should the task be?" in t("Add a task")
    assert t.state["pending_action"] == "add_task"
    t("Finish my lab report tomorrow at 5pm")
    task = t.store.tasks()[0]
    assert task["title"] == "Finish my lab report" and t.state["pending_action"] is None
    assert t.state["last_referenced_entity"] == {"kind": "task", "id": task["id"], "title": "Finish my lab report"}
    assert t("Actually, Friday").startswith("Updated task: Finish my lab report (due ")
    changed = t.store.tasks()
    due = datetime.fromisoformat(changed[0]["due"].replace("Z", "+00:00")).astimezone()
    assert len(changed) == 1 and changed[0]["id"] == task["id"] and (due.weekday(), due.hour) == (4, 17)  # the time is kept
    t("call it Physics lab report")
    assert t.store.tasks()[0]["title"] == "Physics lab report"
    t("I've finished it")
    assert t.store.tasks("done")[0]["id"] == task["id"]
    assert not t.a.llm.seen


def test_pending_task_is_dropped_when_the_topic_changes(talk):
    t = talk({"content": "Paris."})
    t("add a task")
    assert t("what is the capital of France?") == "Paris."
    assert t.state["pending_action"] is None and not t.store.tasks()
    t("add a task")
    assert t("never mind") == "Okay, I've left it." and not t.store.tasks()


def test_reminder_waits_for_its_time(talk):
    t = talk()
    t("remind me to call the bank")
    assert "didn't catch a time" in t("um the usual")
    assert "tomorrow at 9:00 AM" in t("tomorrow at 9am")
    assert "tomorrow at 11:00 AM" in t("make it 11am tomorrow")
    assert len(t.store.reminders()) == 1


def test_a_friday_much_later_is_not_a_correction(talk):
    t = talk(*[{"content": "Fine."}] * 7)
    t("add task pay rent tomorrow")
    for text in ("how are you", "tell me a fact", "another please", "and one more", "nice work"):
        t(text)
    before = t.store.tasks()[0]["due"]
    t("actually, friday")
    assert t.store.tasks()[0]["due"] == before


def test_state_survives_a_restart(talk):
    t = talk()
    t("add a task")
    t.close()
    again = talk()
    again("Buy ink tomorrow")
    assert again.store.tasks()[0]["title"] == "Buy ink"


# The model
def test_model_cannot_delete_what_the_user_only_corrected(talk):
    t = talk(call("delete_task", title="Essay"), {"content": "I can move it if you give me a date."})
    t("add task essay")
    t("hmm the essay needs a different plan")
    assert len(t.store.tasks()) == 1
    turn = t.turn("hmm the essay needs a different plan")
    assert (turn["action"], turn["ok"]) == ("delete_task", 0) and "did not ask to remove" in turn["calls"]


def test_a_successful_action_answers_in_the_tools_own_words(talk):
    t = talk(call("add_task", title="Call bank", when="tomorrow"))
    assert t("I should ring the bank tomorrow, note that down") == "Added task: Call bank (due tomorrow)"
    turn = t.turn("I should ring the bank tomorrow, note that down")
    assert (turn["action"], turn["ok"]) == ("add_task", 1) and len(t.a.llm.seen) == 1


def test_failed_tool_call_is_reported_and_stored(talk):
    t = talk(call("complete_task", title="unicorn"), {"content": "I couldn't find a task like that."})
    assert t("I finished the unicorn") == "I couldn't find a task like that."
    assert t.turn("I finished the unicorn")["ok"] == 0


def test_an_action_is_not_repeated_to_fix_a_sentence(talk):
    t = talk(call("add_task", title="Ink"), call("add_task", title="Ink"), {"content": "I've emailed Sam and added it."})
    reply = t("buy ink, and then tell Sam")
    assert len(t.store.tasks()) == 1 and "I haven't actually done that" in reply


@pytest.mark.parametrize("text, done, claim", [
    ("I've started a Claude session for that.", set(), True), ("I've started a Claude session for that.", {"start_claude_work"}, False),
    ("I've emailed your tutor.", {"add_task"}, True), ("Your essay has been submitted.", set(), True), ("Added task: ink", {"add_task"}, False),
    ("Paris is the capital.", set(), False), ("I'll send the message to your professor right away.", set(), True),
    ("Dear Professor, I'll be ten minutes late today.", set(), False),
])
def test_claims_need_a_matching_result(text, done, claim):
    assert claims_action(text, done) is claim


def test_copied_wording_is_not_taken_for_an_action(talk):
    t = talk(call("delete_task", title="printer paper"), {"content": "Removed task: Buy printer paper"}, call("complete_task", title="printer paper"))
    t("add task buy printer paper")
    assert t("oh I already got the printer paper") == "Completed task: Buy printer paper"
    calls = json.loads(t.turn("oh I already got the printer paper")["calls"])
    assert [(c["name"], c["ok"]) for c in calls] == [("delete_task", False), ("complete_task", True)]


@pytest.mark.parametrize("text, claim", [("Removed task: Ink", True), ("Task added: Ink", True), ("Reminder set for 5pm.", True), ("Set theory is a branch of maths.", False),
                                         ("Finished goods are ready to sell.", False), ("Moved by the music, she cried.", False)])
def test_echoes_of_results(text, claim):
    assert claims_action(text) is claim


def test_the_model_always_knows_the_current_tasks(talk):
    t = talk({"content": "The tax form."}, {"content": "Nothing."})
    t("add task tax form by tomorrow")
    t("which of my tasks is most urgent")
    assert "Tax form (due tomorrow)" in t.a.llm.seen[0][0]["content"]
    t("I've finished it")
    t("and what is left for me")
    assert "They have no open tasks." in t.a.llm.seen[1][0]["content"]


@pytest.mark.parametrize("given, text, result", [
    ("Wednesday", "it moved to Wednesday", "Wednesday"),  # copied, as asked
    ("2026-12-29", "it got pushed back to 30 December 2026", "2026-12-30"),  # worked out, and wrong
    ("2026-12-30", "it got pushed back to 30 December 2026", "2026-12-30"),
    ("every day at 9am", "remind me to stretch at 9am", "at 9am"),  # invented a repeat
    ("weekdays 9am", "remind me every weekday at 9am", "weekdays 9am"),
    ("Friday", "yes, add it please", "Friday"),  # said earlier
])
def test_dates_come_from_the_user(given, text, result):
    assert users_time(given, text) == result


def test_a_day_named_twice_is_one_date():
    day = datetime.now() + timedelta(days=2)
    assert users_time("2001-01-01", f"it moved to {day:%A} {day.day} {day:%B %Y}") == f"{day:%Y-%m-%d}"


def test_a_date_that_matches_none_of_several_is_refused(talk):
    t = talk(call("add_task", title="Essay", when="2031-05-05"), call("add_task", title="Essay", when="Monday"))
    assert t("track the essay for Monday, the talk is on Friday").startswith("Added task: Essay (due ")
    assert [(c["ok"]) for c in json.loads(t.turn("track the essay for Monday, the talk is on Friday")["calls"])] == [False, True]


def test_two_commands_in_one_sentence(talk):
    t = talk({"content": "When should I remind you?"})
    reply = t("add milk to my tasks and remind me to call Sam tomorrow at 9am")
    assert "Added task: Milk" in reply and "Reminder set: Call Sam (tomorrow at 9:00 AM)" in reply
    assert [x["title"] for x in t.store.tasks()] == ["Milk"] and [r["text"] for r in t.store.reminders()] == ["Call Sam"]
    t("add task bread and butter")
    assert "Bread and butter" in [x["title"] for x in t.store.tasks()]
    t("add eggs to my tasks and remind me to call the bank")  # the second has no time, so the model takes both
    assert len(t.a.llm.seen) == 1 and len(t.store.tasks()) == 2


def test_picking_a_session_by_what_it_was_about(talk):
    t = talk(on=True)
    t("show my claude code sessions")
    assert "Fix login bug" in t("which one was about the login problem?")
    assert "Bakery landing page" in t("the one with sourdough")


# Services
def test_services_report_their_real_state(talk):
    t = talk({"content": "Blackboard software."})
    assert "isn't connected yet" in t("what's new on e dimension?")
    assert "hasn't been built yet" in t("what about telegram")
    assert "No chats have been imported yet" in t("read my whatsapp messages")
    assert "not built yet" in t.a.services.lines() and "not configured" in t.a.services.lines()
    t("who makes eDimension")  # general knowledge, not a request for data
    assert len(t.a.llm.seen) == 1


def test_a_service_becoming_available_changes_answers_and_tools(talk):
    t = talk({"content": "Hello."}, {"content": "Hello."})
    offered = []
    chat = t.a.llm.chat
    t.a.llm.chat = lambda m, tools, *rest: offered.append({x["function"]["name"] for x in tools}) or chat(m, tools, *rest)
    t("what is Claude Code good for")
    assert "list_claude_sessions" not in offered[0]
    assert "connected" in t("connect cloud code")
    t("so what is Claude Code good for")
    assert "list_claude_sessions" in offered[1]
    assert "deleted my index" in t("disconnect claude code")
    assert t.a.claude.history.count() == 0 and "isn't connected" in t("show my claude code sessions")


def test_unreadable_history_is_temporary_not_missing(talk, tmp_path):
    t = talk(on=True)
    t.a.claude.history.folder = lambda: tmp_path / "gone"
    assert "can't reach it right now" in t("show my claude code sessions")


# Sessions
def test_searching_picking_and_asking_about_sessions(talk, monkeypatch):
    monkeypatch.setenv("FAKE_LIVE", json.dumps([{"sessionId": "bbbb", "status": "busy", "kind": "interactive"}]))
    t = talk(on=True)
    found = t("search my cloud code sessions for sourdough")
    assert "Bakery landing page" in found and "Login" not in found
    assert "1 open now" in t("list my claude code sessions")
    detail = t("what about the second one?")
    assert "Fix login bug" in detail and "working now" in detail and "cookie flag" in detail
    assert "working now" in t("did it finish?")
    assert "can't type into a session you have open" in t("tell it to add tests")
    assert "Fix login bug" in t("which claude sessions are active right now")


def test_session_text_stays_out_of_unrelated_requests(talk):
    t = talk({"content": "Paris."}, on=True)
    t("search claude code for sourdough")
    t("what is the capital of France")
    assert "sourdough banner" not in json.dumps(t.a.llm.seen)


def test_history_survives_odd_files(talk):
    odd = [{"type": "user"}, {"type": "assistant", "message": "text"}, ["list"], {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "no such file"}]}},
           {"type": "user", "isMeta": True, "message": {"content": "hidden"}}, {"type": "new-kind", "x": 1}]
    t = talk(on=True)
    path = session(t.folder, "cccc", "", [("user", "Plan the <system-reminder>secret</system-reminder>garden")], hours_ago=0, extra=odd)
    with open(path, "a", encoding="utf-8") as f:
        f.write('not json\n{"type": "user", "half')
    reply = t("show my claude code sessions")
    assert "3 Claude Code sessions" in reply and "Plan the garden" in reply and "secret" not in reply
    assert "1 of its last 1 tool results" in t("the first one")
    read = t.a.claude.history.get("cccc")["read_to"]
    assert read < path.stat().st_size  # the unfinished line is read once it is complete


# Work given to Claude
def test_starting_work_needs_permission_then_reports_the_real_result(talk, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    t = talk(on=True)
    assert "Shall I turn it on and start?" in t("ask cloud code to build a slow landing page")
    assert not t.a.claude.runner.runs()
    assert "I've given this to a new Claude Code session" in t("yes")
    assert wait(lambda: t.a.claude.runner.runs()[0]["progress"], 10)
    assert "still running" in t("did it finish?")
    assert t.state["last_referenced_entity"]["kind"] == "claude_run"
    assert "Stopped the Claude Code session" in t("cancel it")
    assert t.a.claude.runner.runs()[0]["status"] == "stopped"
    assert t.log()[0]["key"] is None and t.log()[0]["prompt"] == "build a slow landing page"


def test_finished_work_is_announced_and_can_be_continued(talk):
    t = talk(work=True)
    t("ask claude to build a landing page")
    assert wait(lambda: t.a.claude.runner.runs()[0]["status"] == "done", 15)
    assert wait(lambda: "is finished" in t.store.messages(t.a.conversation_id)[-1]["text"])
    assert "Built the page and checked it." in t("did it finish?")
    t("tell it to add a menu")
    assert wait(lambda: t.a.claude.runner.runs()[0]["status"] == "done", 15)
    first, second = t.log()
    assert second["args"][second["args"].index("--resume") + 1].startswith("session-") and second["prompt"] == "add a menu"
    assert "acceptEdits" in first["args"] and first["cwd"] == second["cwd"]


@pytest.mark.parametrize("job, runs", [("a page", ["work", "review", "follow_up", "review"]), ("a picky page", ["work", "review", "follow_up", "review"])])
def test_review_rounds_end(talk, job, runs):
    t = talk(work=True)
    t(f"ask claude code to build {job} and have another session review it")
    done = lambda: [r["kind"] for r in t.a.claude.runner.runs()][::-1] == runs and all(r["status"] == "done" for r in t.a.claude.runner.runs())
    assert wait(done, 30)
    time.sleep(0.5)
    assert len(t.log()) == 4 and "plan" in t.log()[1]["args"]


@pytest.mark.parametrize("word, status, says", [("limit", "limited", "limit was reached"), ("crash", "failed", "something broke"), ("paid", "failed", "API key")])
def test_failures_are_specific(talk, word, status, says):
    t = talk(work=True)
    t(f"ask claude code to {word} test")
    assert wait(lambda: t.a.claude.runner.runs()[0]["status"] == status, 15), t.a.claude.runner.runs()
    assert says in t("did it finish?") and len(t.log()) == 1  # never retried by itself


def test_paid_accounts_are_refused(talk, monkeypatch):
    monkeypatch.setenv("FAKE_AUTH", json.dumps({"loggedIn": True, "authMethod": "console", "subscriptionType": None}))
    t = talk(work=True)
    assert "I won't start work that could cost extra" in t("ask claude code to build a page")
    assert not t.a.claude.runner.runs() and not t.log()


def test_stop_ends_sessions_and_restart_never_reruns_them(talk):
    t = talk(work=True)
    t("ask claude code to do a slow job")
    assert wait(lambda: t.a.claude.runner.runs()[0]["progress"], 10)
    t.a.submit("stop")
    assert wait(lambda: t.a.claude.runner.runs()[0]["status"] == "stopped")
    t.a.control.resume()
    with t.store.lock:
        t.store.db.execute("UPDATE claude_run SET status='running'")
    t.a.claude.runner.recover()
    assert "was not started again" in t("did it finish?") and len(t.log()) == 1


def test_existing_projects_are_worked_on_in_a_copy_or_read_only(talk, tmp_path):
    t = talk(work=True)
    for name, git in (("Garden", True), ("Shed", False)):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "index.html").write_text("hi")
        if git:
            subprocess.run(["git", "init", "-q", str(folder)], check=True)
        session(t.folder, name, name, [("user", "hello")], str(folder))
    t("show my claude code sessions")
    assert "separate copy of Garden" in t("ask claude code to add a map in the Garden project")
    assert "reading only" in t("ask claude code to add a map in the Shed project")
    assert wait(lambda: len(t.log()) == 2, 15)
    by_folder = {Path(x["cwd"]).name: x["args"] for x in t.log()}
    assert "--worktree" in by_folder["Garden"] and "plan" in by_folder["Shed"]
    assert "I don't know a project called" in t("ask claude code to add a map in the Moon project")


def test_nothing_that_bills_an_api_is_passed_on(monkeypatch):
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDECODE"):
        monkeypatch.setenv(key, "x")
    env = clean_environment()
    assert "PATH" in {k.upper() for k in env} and not {"ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDECODE"} & set(env)


def test_school_answers_and_adding_to_a_calendar(talk, monkeypatch):
    t = talk({"content": "", "tool_calls": [{"function": {"name": "add_event", "arguments": {"title": "Lunch", "when": "tomorrow at 1pm"}}}]},
             {"content": "I can't change your calendar yet."})
    t.store.create("task", title="Lab report", due=datetime.now().date().isoformat())
    assert "- Lab report (due today)" in t("What is due this week?")
    assert t("mark it as done") == "Completed task: Lab report"
    assert "No school service is connected" in t("Did any deadline change?")
    ask = "add lunch to my calendar tomorrow at 1pm"
    assert "isn't connected yet" in t(ask) and not t.a.llm.seen
    monkeypatch.setattr(t.a.checks.sources["calendar"], "ready", lambda: True)  # a link that can only be read
    t(ask)
    assert t.turn(ask)["action"] == "add_event" and t.turn(ask)["ok"] == 0


def test_work_stopped_by_the_limit_carries_on_once_after_the_reset(talk):
    t = talk(work=True)
    t("ask claude code to do the limit job")
    runs = t.a.claude.runner
    assert wait(lambda: runs.runs()[0]["status"] == "limited")
    assert "I'll carry on then" in runs.runs()[0]["result"] and runs.runs()[0]["resume_at"]
    runs.resume_due()  # not yet
    assert len(runs.runs()) == 1

    def due(ago):
        with t.store.lock:
            t.store.db.execute("UPDATE claude_run SET resume_at=? WHERE status='limited'", (iso(datetime.now(timezone.utc) - ago),))
    due(timedelta(days=3))
    runs.resume_due()  # far too late to do it unasked
    assert len(runs.runs()) == 1
    due(timedelta(minutes=1))
    t.a.control.stop()
    t.a.control.resume()
    runs.resume_due()  # Stop also drops what was waiting
    assert len(runs.runs()) == 1
    due(timedelta(minutes=1))
    runs.resume_due()
    runs.resume_due()
    assert len(runs.runs()) == 2 and runs.runs()[0]["kind"] == "follow_up" and runs.runs()[0]["session_id"] == runs.runs()[1]["session_id"]
    assert wait(lambda: runs.runs()[0]["status"] == "limited")


def test_a_long_session_of_the_users_is_announced_once(talk):
    t = talk(on=True)
    c, told = t.a.claude, []
    t("show my claude code sessions")
    id = c.history.recent()[0]["id"]
    c.tell = lambda title, detail: told.append((title, detail))
    live = {id: {"status": "busy"}}
    c.live = lambda: dict(live)
    os.utime(c.history.files()[0])
    now = time.time()
    c.notice_finished(now)
    c.notice_finished(now + 1200)
    live[id] = {"status": "idle"}
    c.notice_finished(now + 1260)
    c.notice_finished(now + 1320)
    assert len(told) == 1 and "21 minutes" in told[0][1] and "waiting for you" in told[0][1]
    live[id] = {"status": "busy"}
    c.notice_finished(now + 1400)
    live.clear()
    c.notice_finished(now + 1500)  # too short to mention
    assert len(told) == 1


def test_claude_ai_exports_and_summaries(talk, tmp_path):
    t = talk({"content": "You planned a trip."}, on=True)
    path = tmp_path / "export.zip"
    chat = {"uuid": "u1", "name": "Trip to Kyoto", "created_at": "2026-11-01T08:00:00Z", "chat_messages": [
        {"sender": "human", "text": "Plan three days in Kyoto", "created_at": "2026-11-01T08:00:00.123456Z"},
        {"sender": "assistant", "text": "", "content": [{"type": "text", "text": "Day one: Fushimi Inari."}], "created_at": "2026-11-01T08:01:00Z"}]}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("data/conversations.json", json.dumps([chat, {"uuid": "empty", "chat_messages": []}, "junk"]))
    h = t.a.claude.history
    assert h.import_export(str(path)) == 1 and h.import_export(str(path)) == 1  # again replaces
    h.refresh()
    said = t("search my claude code sessions for Fushimi")
    assert "Trip to Kyoto" in said and "Claude.ai" in said
    said = t("summarise it")
    assert "summarised by your local model" in said and "You planned a trip." in said
    assert "Day one: Fushimi Inari." in t.a.llm.seen[-1][-1]["content"]
    assert "from your Claude.ai export" in t("tell it to add a fourth day")
    path.write_bytes(b"not a zip")
    with pytest.raises(ValueError, match="couldn't read"):
        h.import_export(str(path))
