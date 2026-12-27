"""Writes conversation-cases.json: how the Windows app understands whole conversations.

Each conversation goes through the real Windows assistant, with a scripted model, a made-up
Claude history and tests/fake_claude.py. The Android unit tests replay it. Where the phone
differs on purpose, the turn below says what it does instead and why.
Run it again after changing conversation.py, names.py, router.py or the checks on a model:
  .venv\\Scripts\\python.exe shared\\make_conversation_cases.py
"""
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
TEMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["MOLLY_DATA"] = str(Path(TEMP.name) / "data")

from molly import conversation, names, when  # noqa: E402
from molly.assistant import _REMOVE, Assistant, claims_action  # noqa: E402
from molly.config import Config  # noqa: E402
from molly.store import Store  # noqa: E402
from molly.tools import ToolError, users_time  # noqa: E402
from test_conversation import FAKE, session  # noqa: E402
from test_core import FakeModel, FakeVoice, call, wait  # noqa: E402

# A Monday far enough ahead that reminders set "tomorrow" are never in the past.
NOW = datetime(2030, 3, 4, 10, 0)


class Fixed(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)


NO_CLAUDE = "runs on your Windows computer, so this needs the Molly app for Windows. Pair this phone with it in Settings."
SAY = "Claude Code " + NO_CLAUDE
YES_SAY, GOT_SAY = "Yes, Claude Code. It " + NO_CLAUDE, "Got it, Claude Code. It " + NO_CLAUDE
WHATSAPP = "Imported WhatsApp chats stay on your Windows computer. Search them on its Imported chats page. I can't see live messages or send any."


def windows(**more):
    """A request about Claude Code: a paired phone hands it to Windows."""
    return "Claude Code runs on Windows, so the phone hands the request over.", {"tool": "ask_windows", "args": {}, "reply": None, "pending": None, **more}


def alone(reply, **more):
    """The same on a phone that isn't paired."""
    return "Without a paired computer the phone says Claude Code needs Windows.", {"tool": None, "args": {}, "reply": reply, "pending": None, **more}


def service(label):
    """Something connected on Windows: a paired phone hands it over."""
    return f"{label} is connected on Windows, so the phone hands the request over.", {"tool": "ask_windows", "args": {}, "reply": None, "pending": None}


def whatsapp():
    return "Imported chats are never synced, so the phone can't search them.", {"tool": None, "args": {}, "reply": WHATSAPP}


def turns(*items):
    return [(t, None) if isinstance(t, str) else t for t in items]


# name, settings, model script, turns. A turn is its text, or (text, what the phone does differently).
FAILED = ("Can you see my cloud code sessions yet?", "Cloud code, cloud code.", "Not cloud, C-L-A-U-D-E.")
CONVERSATIONS = [
    ("the reported conversation, unpaired", {"paired": False}, [], turns(
        (FAILED[0], alone(SAY)), (FAILED[1], alone(YES_SAY)), (FAILED[2], alone(GOT_SAY)), ("yes please", alone(SAY)),
        ("did it finish?", alone(SAY)))),
    ("the reported conversation, paired, not connected on Windows", {}, [], turns(
        (FAILED[0], windows()), (FAILED[1], windows()), (FAILED[2], windows()), ("yes please", windows()))),
    ("the reported conversation, connected on Windows", {"on": True}, [], turns(
        (FAILED[0], windows()), (FAILED[1], windows()), (FAILED[2], windows()))),
    ("correcting a first message that was not understood", {"on": True}, [{"content": "Which service do you mean?"}], turns(
        "Can you check the cloud thing?", ("No, I meant C L A U D E code", windows()))),
    ("a real cloud question", {"on": True}, [{"content": "Renting computers."}], turns(
        ("show my claude code sessions", windows()), "what is cloud computing?")),
    ("asking what was meant, answered", {"on": True}, [], turns("show my cloud sessions", ("Claude", windows()))),
    ("asking what was meant, answered no", {"on": True}, [{"content": "Virtual machines."}], turns("show my cloud sessions", "the second one")),
    ("a task asked for, then corrected", {}, [], turns(
        "Add a task", "Finish my lab report tomorrow at 5pm", "Actually, Friday", "call it Physics lab report", "did it finish?", "I've finished it")),
    ("topic changes while a task is wanted", {}, [{"content": "Paris."}], turns(
        "add a task", "what is the capital of France?", "add a task", "never mind")),
    ("a reminder waits for its time", {}, [], turns("remind me to call the bank", "um the usual", "tomorrow at 9am", "make it 11am tomorrow")),
    ("a reminder asked for bare", {}, [], turns("remind me", "to water the plants", "at 5pm", "delete it")),
    ("a Friday much later is not a correction", {}, [{"content": "Fine."}] * 7, turns(
        "add task pay rent tomorrow", "how are you", "tell me a fact", "another please", "and one more", "nice work", "actually, friday")),
    ("delete it, and move a task by name", {}, [{"content": "Fine."}] * 2, turns(
        "add task essay", "move the essay deadline to friday", "delete it", "delete it")),
    ("the model may not be asked to delete", {}, [call("delete_task", title="essay"), {"content": "I can move it if you give me a date."}], turns(
        "add task essay", "hmm the essay needs a different plan")),
    ("copied wording is not an action", {}, [call("delete_task", title="printer paper"), {"content": "Removed task: Buy printer paper"},
                                             call("complete_task", title="printer paper")], turns(
        "add task buy printer paper", "oh I already got the printer paper")),
    ("an ordinary request the model handles", {}, [call("add_task", title="Call bank", when="tomorrow")], turns(
        "I should ring the bank tomorrow, note that down", "actually friday")),
    ("questions about the tasks", {}, [{"content": "The tax form."}, {"content": "Nothing."}], turns(
        "add task tax form by tomorrow", "which of my tasks is most urgent", "I've finished it", "and what is left for me")),
    ("two commands in one sentence", {}, [{"content": "When should I remind you?"}], turns(
        "add milk to my tasks and remind me to call Sam tomorrow at 9am", "add task bread and butter", "add eggs to my tasks and remind me to call the bank")),
    ("a tool that fails", {}, [call("complete_task", title="unicorn"), {"content": "I couldn't find a task like that."}], turns("I finished the unicorn")),
    ("services say what they really are", {}, [{"content": "Blackboard software."}], turns(
        ("what's new on e dimension?", service("eDimension")), "what about telegram", ("read my whatsapp messages", whatsapp()), "who makes eDimension",
        ("any new emails?", service("School email")))),
    ("school and ads questions", {}, [{"content": "Fine."}], turns(
        ("Did any deadline change?", service("School")), ("what should I work on today", service("School")), ("add lunch to my calendar tomorrow", service("Google Calendar")),
        "tell me a joke")),
    ("a service asked for on an unpaired phone", {"paired": False}, [], turns(
        ("any new emails?", ("The phone says it needs Windows.", {"tool": None, "args": {}, "reply": "Email " + NO_CLAUDE, "pending": None})))),
    ("connecting and disconnecting", {}, [{"content": "Hello."}] * 2, turns(
        "what is Claude Code good for", ("connect cloud code", windows()), "so what is Claude Code good for", ("disconnect claude code", windows()))),
    ("searching, picking and asking about sessions", {"on": True}, [{"content": "Paris."}, {"content": "Did what finish?"}], turns(
        ("search my cloud code sessions for sourdough", windows()), ("list my claude code sessions", windows()),
        ("what about the second one?", windows()), ("did it finish?", windows()), ("tell it to add tests", windows()),
        ("which claude sessions are active right now", windows()), "what is the capital of France", "did it finish?")),
    ("picking a session by what it was about", {"on": True}, [], turns(
        ("show my claude code sessions", windows()), ("which one was about the login problem?", windows()), ("the one with sourdough", windows()))),
    ("work for Claude", {"work": True}, [], turns(
        ("ask claude code to build a slow landing page", windows()), ("did it finish?", windows()), ("cancel it", windows()))),
]

NAMES = ["cloud code", "Claud code sessions", "clawed code", "my claude-code runs", "ask claude", "C-L-A-U-D-E", "C. L. A. U. D. E.",
         "check e dimension", "any news on eDimention", "open my portal", "how are my meta adds doing", "what's app messages", "tele gram"]
ORDINARY = ["what is cloud computing", "is my photo in the cloud", "compare cloud storage prices", "how do clouds form", "google cloud code",
            "what's up", "the telegraph was invented when", "a new dimension of learning", "it's cloudy", "U.S.A. facts", "plan A or B"]
# A reply, and the tools that had run.
CLAIMS = [("I've started a Claude session for that.", []), ("I've started a Claude session for that.", ["start_claude_work"]),
          ("I've emailed your tutor.", ["add_task"]), ("Your essay has been submitted.", []), ("Added task: ink", ["add_task"]),
          ("Paris is the capital.", []), ("I've added that.", []), ("I\u2019ll remind you tonight.", []), ("I'll keep that in mind.", []),
          ("It has been deleted.", []), ("I've added that.", ["add_task"]), ("Removed task: Ink", []), ("Task added: Ink", []),
          ("Reminder set for 5pm.", []), ("Set theory is a branch of maths.", []), ("Finished goods are ready to sell.", []),
          ("Moved by the music, she cried.", [])]
REMOVALS = ["delete the essay", "please cancel my reminder", "get rid of it", "take milk off my list", "I don't need that any more",
            "actually Friday", "hmm the essay needs a different plan", "move it to Monday", "I finished the unicorn", "never mind"]
# The time a model gave, and what the user had said.
TIMES = [("Wednesday", "it moved to Wednesday"), ("2030-03-05", "it got pushed back to 6 March 2030"), ("2030-03-06", "it got pushed back to 6 March 2030"),
         ("every day at 9am", "remind me to stretch at 9am"), ("weekdays 9am", "remind me every weekday at 9am"), ("Friday", "yes, add it please"),
         ("2001-01-01", "it moved to Wednesday 6 March 2030"), ("2031-05-05", "track the essay for Monday, the talk is on Friday"),
         ("every friday 2030-01-01", "every friday at 5pm remind me")]


def run(folder, settings, script, items):
    """One conversation through the Windows assistant. Returns the turns."""
    history = folder / "claude"
    session(history, "aaaa", "Bakery landing page", [("user", "Build a landing page for the bakery"), ("assistant", "The page is ready with a sourdough banner.")])
    session(history, "bbbb", "Fix login bug", [("user", "Login fails on Safari"), ("assistant", "The cookie flag was wrong.")], "C:\\Work\\Shop", 5)
    os.environ["FAKE_LOG"] = str(folder / "log.jsonl")
    on, work = settings.get("on", False), settings.get("work", False)
    config = Config(claude_history=on or work, claude_work=work, claude_folder=str(folder / "new"))
    seen = []
    real = conversation.understand

    def watch(*args):
        seen.append(real(*args))
        return seen[-1]

    store = Store(folder / "m.db")
    a = Assistant(store, config, lambda *e: None, FakeVoice(), FakeModel(*script))
    a.claude._command, a.claude.history.folder = FAKE, lambda: history
    conversation.understand = watch
    stable: dict[str, str] = {}

    def fixed(value):
        """Random record ids become task-1, reminder-2 and so on."""
        for real_id, name in stable.items():
            value = value.replace(real_id, name)
        return value

    made = []  # the record each tool call was about, as it happened
    act = a.actions.run

    def record(*args):
        ok, result = act(*args)
        made.append(getattr(result, "entity", None))
        return ok, result

    a.actions.run = record
    out = []
    try:
        a.start()
        for text, differs in items:
            done = lambda: store.query("SELECT COUNT(*) n FROM turn")[0]["n"]
            before = done()
            made.clear()
            assert a.submit(text) and wait(lambda: done() > before, 15), f"no reply to {text!r}"
            said = store.messages(a.conversation_id)[-1]["text"]
            assert not said.startswith("Something went wrong"), f"{text!r}: {said}"  # usually the script ran out
            u, state = seen[-1], store.conversation_state(a.conversation_id)
            turn = store.query("SELECT t.* FROM turn t JOIN message m ON m.id=t.message_id ORDER BY m.rowid DESC LIMIT 1")[0]
            calls, entities = [], iter(made)
            for c in json.loads(turn["calls"]):
                found = None
                # A refused call never reached the tool, so has nothing recorded.
                entity = next(entities, None) if c["ok"] or not c["result"].startswith("Not done") else None
                if c["ok"] and entity and "claude" not in entity["kind"]:
                    stable.setdefault(entity["id"], f"{entity['kind']}-{len(stable) + 1}")
                    found = {**entity, "id": stable[entity["id"]]}
                calls.append({"name": c["name"], "ok": c["ok"], "entity": found})
            route = u.route
            expect = {"kind": u.kind, "text": u.text, "tool": route.tool if route else None,
                      "args": {k: fixed(v) for k, v in route.args.items()} if route else {},
                      "reply": route.reply if route else None, "topic": state["current_topic"], "pending": state["pending_action"],
                      "more": [[r.tool, r.args] for r in u.more]}
            entry = {"text": text, "expect": expect, "calls": calls}
            if differs:
                entry["differs"], change = differs
                expect.update(change)
                entry["calls"] = []  # the phone runs nothing itself on these turns
            out.append(entry)
    finally:
        conversation.understand = real
        a.close()
        store.close()
    return out


def main() -> None:
    when.datetime = Fixed
    conversations = []
    for i, (name, settings, script, items) in enumerate(CONVERSATIONS):
        folder = Path(TEMP.name) / str(i)
        folder.mkdir()
        conversations.append({"name": name, "paired": settings.get("paired", True), "turns": run(folder, settings, script, items)})

    def app(text):
        found = names.find(names.join_spelling(text), "claude_code")
        return found.app.id if found else None

    def users(given, text):
        try:
            return users_time(given, text)
        except ToolError:
            return None

    data = {
        "about": "Made by make_conversation_cases.py. A turn with 'differs' is where the phone does something else on purpose.",
        "now": NOW.isoformat(),
        "conversations": conversations,
        "names": [[t, app(t)] for t in NAMES + ORDINARY],
        "times": [[given, text, users(given, text)] for given, text in TIMES],
        "claims": [[text, done, claims_action(text, set(done))] for text, done in CLAIMS],
        "removals": [[t, bool(_REMOVE.search(t))] for t in REMOVALS],
    }
    out = Path(__file__).with_name("conversation-cases.json")
    out.write_text(json.dumps(data, ensure_ascii=False, indent=0) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(conversations)} conversations, {sum(len(c['turns']) for c in conversations)} turns, "
          f"{sum('differs' in t for c in conversations for t in c['turns'])} differ on the phone")


if __name__ == "__main__":
    main()
