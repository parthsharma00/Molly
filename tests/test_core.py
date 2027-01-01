import json
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from molly import router
from molly.assistant import Assistant, SentenceFeeder, claims_action
from molly.config import Config
from molly.control import Stopped
from molly.llm import ModelUnavailable, Ollama
from molly.store import Store, iso, parse_iso
from molly.tools import Tool
from molly.voice.hotkey import PushToTalk
from molly.voice.tts import speakable


class FakeModel:
    """Plays back scripted replies. A callable step runs with (token, on_text)."""

    def __init__(self, *steps):
        self.steps, self.seen = list(steps), []

    def chat(self, messages, tools, token, on_text):
        self.seen.append(json.loads(json.dumps(messages)))
        step = self.steps.pop(0)
        if callable(step):
            return step(token, on_text)
        if isinstance(step, Exception):
            raise step
        if step.get("content"):
            on_text(step["content"])
        return {"role": "assistant", "content": "", **step}


class FakeVoice:
    def __init__(self):
        self.said, self.cancelled = [], 0

    def say(self, text):
        self.said.append(text)

    def cancel(self):
        self.cancelled += 1


def call(name, **args):
    return {"tool_calls": [{"function": {"name": name, "arguments": args}}]}


def wait(condition, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def make(tmp_path):
    made = []

    def build(*steps, start=True):
        store = Store(tmp_path / "m.db")
        a = Assistant(store, Config(quiet_from="", quiet_to=""), lambda *e: a_events.append(e), FakeVoice(), FakeModel(*steps))
        a.events = a_events = []
        if start:
            a.start()
        made.append(a)
        return a

    yield build
    for a in made:
        a.close()
        a.store.close()


def replies(a):
    return [m["text"] for m in a.store.messages(a.conversation_id) if m["role"] == "assistant"]


# Commands
@pytest.mark.parametrize("text, tool, args", [
    ("Hey Molly, please add a task to buy milk tomorrow", "add_task", {"title": "Buy milk"}),
    ("add task finish lab report by Friday 5pm", "add_task", {"title": "Finish lab report"}),
    ("At task finish the lab report tomorrow at 5pm.", "add_task", {"title": "Finish the lab report"}),
    ("add groceries to my to-do list", "add_task", {"title": "Groceries"}),
    ("Remind me to call mum tomorrow at 7pm.", "set_reminder", {"text": "Call mum"}),
    ("remind me tomorrow at 7pm to call mum", "set_reminder", {"text": "Call mum"}),
    ("remind me in five minutes to stretch", "set_reminder", {"text": "Stretch"}),
    ("remind me every weekday at 9am to check email", "set_reminder", {"text": "Check email"}),
    ("mark lab report as done", "complete_task", {"title": "lab report"}),
    ("cancel reminder to call mum", "cancel_reminder", {"text": "call mum"}),
    ("list my tasks", "list_tasks", {}), ("what's on today?", "today", {}),
    ("show me all my reminders", "list_reminders", {}),
    ("remember that my studio group meets on Tuesdays", "remember", {"fact": "my studio group meets on Tuesdays"}),
    ("search history for lab report", "search_history", {"query": "lab report"}),
])
def test_router(text, tool, args):
    route = router.match(text)
    assert route.tool == tool and args.items() <= route.args.items()


@pytest.mark.parametrize("text", [
    "who is Ada Lovelace", "what tasks should I prioritise and why", "explain how reminders work in iOS",
    "remember to buy milk", "stop words in NLP", "what is the time complexity of quicksort",
    "how do I complete task switching faster",
])
def test_open_questions_go_to_the_model(text):
    assert router.match(text) is None and not router.is_stop(text)


def test_stop_words():
    assert all(map(router.is_stop, ["stop", "Stop.", "Molly, stop everything!", "stop it now"]))


def test_commands_work_without_model(make):
    a = make()
    a.submit("add task finish lab report by tomorrow 5pm")
    a.submit("list my tasks")
    a.submit("mark lab report as done")
    assert wait(lambda: len(replies(a)) == 3)
    assert "tomorrow at 5:00 PM" in replies(a)[1]
    done = a.store.tasks("done")[0]
    assert done["source"] == "typed" and done["source_time"] and done["completed_at"]
    assert not a.llm.seen


def test_ambiguous_task_is_not_guessed(make):
    a = make()
    for title in ("Email Tan", "Email Lim"):
        a.store.create("task", title=title)
    a.submit("mark email as done")
    assert wait(lambda: replies(a))
    assert "Which one?" in replies(a)[0] and len(a.store.tasks()) == 2


@pytest.mark.parametrize("text, repeat, hour", [
    ("remind me every weekday at 9am to check email", "weekdays", 9),
    ("remind me every monday at 10am to review ads", "weekly", 10),
    ("remind me every day to stretch", "daily", 9), ("remind me tomorrow at 7pm to call mum", None, 19),
])
def test_reminder_repeats_only_when_asked(make, text, repeat, hour):
    a = make()
    a.submit(text)
    assert wait(lambda: replies(a))
    row = a.store.reminders()[0]
    assert row["repeat"] == repeat and parse_iso(row["due_at"]).astimezone().hour == hour


# Model
def test_model_uses_tools_and_keeps_context(make):
    a = make(call("add_task", title="Call bank", when="tomorrow at 5pm"), {"content": "Sure."})
    a.submit("I should call the bank tomorrow at 5pm, note that down", "voice")
    added = "Added task: Call bank (due tomorrow at 5:00 PM)"  # the tool's own words, not the model's
    assert wait(lambda: replies(a) == [added])
    assert a.store.tasks()[0]["title"] == "Call bank" and " ".join(a.voice.said) == added
    a.submit("thanks a lot")
    assert wait(lambda: len(replies(a)) == 2)
    assert any(m["role"] == "tool" for m in a.llm.seen[-1]) and " ".join(a.voice.said) == added


def test_model_gets_errors_for_bad_arguments(make):
    a = make(call("add_task", title="X", when="last friday of january"), call("nonsense"),
             call("set_reminder", text="x"), {"content": "Sorry."})
    a.submit("do something odd")
    assert wait(lambda: replies(a) == ["Sorry."])
    results = [m["content"] for m in a.llm.seen[-1] if m["role"] == "tool"]
    assert "could not understand" in results[0] and "no tool" in results[1] and "Missing: when" in results[2]
    assert not a.store.tasks()


def test_false_claim_is_corrected_by_acting(make):
    a = make({"content": "I've set a reminder for that."}, call("add_task", title="Ink"), {"content": "Hello."})
    a.submit("keep track of buying ink for me", "voice")
    assert wait(lambda: replies(a) == ["Added task: Ink"])
    assert "you called no tool" in json.dumps(a.llm.seen[1])
    assert a.store.tasks()[0]["title"] == "Ink" and a.voice.said == ["Added task: Ink"]
    a.submit("hello there friend")
    assert wait(lambda: len(replies(a)) == 2)
    assert "I've set a reminder" not in json.dumps(a.llm.seen[-1])


def test_repeated_false_claim_is_admitted(make):
    a = make({"content": "I'll remember that."}, {"content": "I've noted that."})
    a.submit("I am vegetarian by the way", "voice")
    assert wait(lambda: replies(a))
    assert "haven't actually saved" in replies(a)[0] and "noted" not in " ".join(a.voice.said)


@pytest.mark.parametrize("text, claim", [
    ("I've set a reminder to buy ink.", True), ("I\u2019ll remember that.", True), ("Your task has been added.", True),
    ("The capital of Japan is Tokyo.", False), ("Email isn't connected yet, so I can't send that.", False),
    ("Entropy is a measure of disorder.", False), ("You have two tasks left.", False),
    ("Subject: Running late\n\nDear Professor,\n" + "x " * 80 + "I will make sure to catch up.", False),
])
def test_claim_detection(text, claim):
    assert claims_action(text) is claim


def test_model_unavailable_is_explained(make):
    a = make(ModelUnavailable("Ollama isn't running."))
    a.submit("tell me a story")
    assert wait(lambda: replies(a))
    assert replies(a)[0].startswith("Ollama isn't running.") and "help" in replies(a)[0]


def test_approval_gate(make):
    a = make()
    ran = []
    a.actions.tools["spend"] = Tool("spend", "", lambda source: ran.append(1), needs_approval=True)
    ok, message = a.actions.run("spend", {}, a.control.token(), "chat")
    assert not ok and not ran and "approval" in message
    assert a.store.activities()[0]["status"] == "blocked"


# Stop
def test_stop_cancels_running_and_waiting_work(make):
    started = threading.Event()

    def slow(token, on_text):
        on_text("Partial")
        started.set()
        assert wait(lambda: token.cancelled)
        token.check()

    a = make(slow)
    a.submit("long question")
    a.submit("add task must not appear")
    assert started.wait(5)
    a.submit("stop")
    assert a.voice.cancelled
    assert wait(lambda: any("Stopped" in r for r in replies(a)))
    assert a.submit("add task also refused") is False
    a.control.resume()
    time.sleep(0.2)
    assert a.store.tasks() == []  # nothing from before the stop comes back
    assert a.submit("add task fine now")
    assert wait(lambda: len(a.store.tasks()) == 1)


def test_stop_between_model_and_tool_prevents_the_action(make):
    a = make(start=False)

    def reply_then_stop(token, on_text):
        a.control.stop()
        return {"role": "assistant", "content": "", **call("add_task", title="No")}

    a.llm.steps = [reply_then_stop]
    a.start()
    a.submit("please do the thing")
    assert wait(lambda: any("Stopped" in r for r in replies(a)))
    assert a.store.tasks() == []


def test_stop_survives_restart(tmp_path):
    store = Store(tmp_path / "m.db")
    a = Assistant(store, Config(), lambda *e: None, llm=FakeModel())
    a.control.stop()
    a.close()
    b = Assistant(store, Config(), lambda *e: None, llm=FakeModel())
    assert b.control.stopped
    b.control.resume()
    b.close()  # quitting must not count as pressing Stop
    assert store.get_meta("stopped") == "0"
    store.close()


# Reminders
def test_reminders_fire_once_wait_for_resume_and_repeat(make):
    a = make(start=False)
    past = iso(datetime.now(timezone.utc) - timedelta(days=3))
    a.store.create("reminder", text="once", due_at=past)
    daily = a.store.create("reminder", text="daily", due_at=past, repeat="daily")
    gone = a.store.create("reminder", text="cancelled", due_at=past)
    a.store.delete("reminder", gone["id"])
    a.control.stop()
    assert a.scheduler.tick() == 0
    a.control.resume()
    assert a.scheduler.tick() == 2 and a.scheduler.tick() == 0
    assert parse_iso(a.store.get("reminder", daily["id"])["due_at"]) > datetime.now(timezone.utc)
    assert "this was due" in replies(a)[0] and len(a.voice.said) == 2


def test_past_reminder_is_refused(make):
    a = make(start=False)
    ok, message = a.actions.run("set_reminder", {"text": "x", "when": "2020-01-01 10:00"}, None, "manual")
    assert not ok and "already passed" in message


# Push to talk
class Keys:
    def __init__(self, **config):
        self.down, self.now, self.log = set(), 0.0, []
        self.ptt = PushToTalk(Config(**config), lambda: self.log.append("press"), self.log.append,
                              lambda vk: vk in self.down, lambda: None, lambda: self.now)

    def step(self, seconds, *down):
        self.down, self.now = set(down), self.now + seconds
        self.ptt.poll()


ALT, TAB, CLICK = 0xA4, 0x09, 0x01


def test_ptt_hold_and_release():
    k = Keys()
    k.step(0, ALT), k.step(0.2, ALT)
    assert k.log == []
    k.step(0.2, ALT), k.step(1, ALT, CLICK), k.step(1)
    assert k.log == ["press", False]


def test_ptt_ignores_normal_alt_use():
    k = Keys()
    k.step(0, ALT), k.step(0.1)  # tap
    k.step(1, ALT), k.step(0.1, ALT, TAB), k.step(1, ALT), k.step(0.1)  # Alt+Tab, Alt still held
    k.step(1, TAB, ALT), k.step(1, ALT), k.step(1)
    assert k.log == []


def test_ptt_cancels_on_key_limits_length_and_can_be_off():
    k = Keys()
    k.step(0, ALT), k.step(0.4, ALT), k.step(0.1, ALT, TAB), k.step(5, ALT), k.step(1)
    assert k.log == ["press", True]
    k = Keys(max_recording_s=5)
    k.step(0, ALT), k.step(0.4, ALT), k.step(6, ALT), k.step(1, ALT), k.step(1)
    assert k.log == ["press", False]
    k = Keys(push_to_talk=False)
    k.step(0, ALT), k.step(1, ALT)
    assert k.log == []


# Ollama client, against a real socket
@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        hang = threading.Event()

        def log_message(self, *args): ...

        def do_GET(self):
            body = json.dumps({"models": [{"name": "local:1b"}, {"name": "big:cloud"},
                                          {"name": "sneaky", "remote_host": "https://ollama.com"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # never answers, like a model that is still loading
            self.rfile.read(int(self.headers["Content-Length"]))
            self.hang.wait(10)

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{http.server_port}"
    Handler.hang.set()
    http.shutdown()


def test_only_local_models_are_used(server):
    llm = Ollama(Config(ollama_url=server, model="big:cloud"))
    assert llm.models() == ["local:1b"]
    with pytest.raises(ModelUnavailable):
        llm.check()


def test_stop_interrupts_a_silent_model(server, make):
    a = make(start=False)
    llm = Ollama(Config(ollama_url=server, model="local:1b"))
    token, result = a.control.token(), []

    def run():
        try:
            llm.chat([], [], token, print)
        except Exception as exc:
            result.append(type(exc))

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.5)
    assert thread.is_alive()
    a.control.stop()
    thread.join(1)
    assert result == [Stopped]


def test_ollama_not_running():
    with pytest.raises(ModelUnavailable, match="isn't running"):
        Ollama(Config(ollama_url="http://127.0.0.1:9")).check()


# Odds and ends
def test_config_ignores_bad_values(tmp_path):
    path = tmp_path / "c.json"
    path.write_text('{"model": "x", "ptt_hold_ms": "soon", "speech_rate": 1, "junk": 1}')
    config = Config.load(path)
    assert config.model == "x" and config.ptt_hold_ms == 300 and config.speech_rate == 1.0
    path.write_text("not json")
    assert Config.load(path) == Config()


def test_speech_text():
    said = []
    feeder = SentenceFeeder(said.append)
    for piece in ["This is the first sentence", ". Second", " one here"]:
        feeder.feed(piece)
    feeder.flush()
    assert said == ["This is the first sentence.", "Second one here"]
    assert speakable("**Tasks:**\n- Buy `milk`\n- [Site](https://x.com)") == "Tasks:\nBuy milk. Site"
