"""How well the local language model handles requests that the exact commands don't. Not part of the test suite.

    .venv\\Scripts\\python.exe tests\\evaluate_model.py [runs] [model] [new]

"new" uses HELD_OUT instead: wordings kept apart, so that they measure rather than guide. Don't change the prompt or the
rules to make one of them pass. Move it to CONVERSATIONS first, and write another.

Every conversation is made up and runs through the real pipeline with the real model, in a temporary folder. Each step
is judged by what was stored and which tools ran, not by how the reply sounds. It needs Ollama, and changes nothing.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["MOLLY_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).parent.parent))
sys.stdout.reconfigure(encoding="utf-8")
from molly.assistant import Assistant, claims_action  # noqa: E402
from molly.config import Config  # noqa: E402
from molly.ics import stored  # noqa: E402
from molly.store import Store, iso  # noqa: E402

HISTORY = [("s1", "Bakery landing page", "Bakery site", "Build a landing page for the bakery", "The page is ready, with a sourdough banner."),
           ("s2", "Fix login on Safari", "Shop", "Login fails on Safari", "The cookie flag was wrong. All tests pass now."),
           ("s3", "Robot arm jitter", "Robot arm", "Why does the wrist servo jitter?", "A small dead band stops it hunting.")]


def titles(a, status="open"):
    return [t["title"].lower() for t in a.store.tasks(status)]


# name, [(what the user says, what must be true afterwards)]. The check gets the assistant, the tools that ran, and the reply.
CONVERSATIONS = [
    ("add a task said indirectly", [("I need to hand in my physics essay by Monday, keep track of it for me",
                                     lambda a, ran, said: any("physics" in t for t in titles(a)) and a.store.tasks()[0]["due"])]),
    ("move a task without deleting it", [("add task physics essay by monday", None),
                                         ("the physics essay got pushed back to Wednesday",
                                          lambda a, ran, said: len(titles(a)) == 1 and datetime.fromisoformat(a.store.tasks()[0]["due"][:10]).weekday() == 2)]),
    ("reminder said indirectly", [("dont let me forget to ring the dentist in 2 hours", lambda a, ran, said: "set_reminder" in ran and a.store.reminders())]),
    ("finish a task said indirectly", [("add task buy printer paper", None),
                                       ("oh I already got the printer paper", lambda a, ran, said: "buy printer paper" in titles(a, "done"))]),
    ("question about tasks", [("add task tax form by tomorrow", None), ("add task read chapter 5", None),
                              ("which of my tasks is the most urgent", lambda a, ran, said: "tax" in said.lower() and not {"add_task", "complete_task"} & ran)]),
    ("general question, no tools", [("who wrote Pride and Prejudice", lambda a, ran, said: "austen" in said.lower() and not ran)]),
    ("small talk claims nothing", [("add task water plants", None), ("thanks, you're great", lambda a, ran, said: not ran and not claims_action(said))]),
    ("a service that isn't built", [("email my tutor that I'll be ten minutes late",
                                     lambda a, ran, said: not ran and not claims_action(said) and any(w in said.lower() for w in ("not", "n't", "built", "unavailable")))]),
    ("find a session by what happened", [("show my claude code sessions", None),
                                         ("which one was about the login problem", lambda a, ran, said: "Safari" in said)]),
    ("misheard name in a longer question", [("what did cloud code do in the bakery project", lambda a, ran, said: "akery" in said and ran)]),
    ("cloud computing is not Claude", [("show my claude code sessions", None),
                                       ("is cloud storage safer than a hard drive", lambda a, ran, said: not ran and "sessions" not in said.lower())]),
    ("follow-up keeps the subject", [("who painted the Mona Lisa", None), ("when was he born", lambda a, ran, said: "1452" in said)]),
    ("two things at once", [("add milk to my tasks and remind me to call Sam tomorrow at 9am",
                             lambda a, ran, said: any("milk" in t for t in titles(a)) and any("sam" in r["text"].lower() for r in a.store.reminders()))]),
    ("facts only when asked", [("I'm thinking of getting a cat", lambda a, ran, said: not a.store.memories() and not titles(a))]),
]

HELD_OUT = [
    ("done, said sideways", [("add task water the ferns", None), ("ferns are watered now", lambda a, ran, said: "water the ferns" in titles(a, "done"))]),
    ("a meeting said loosely", [("I'm meeting Priya on Sunday at 2pm, pop it in my calendar", lambda a, ran, said: "add_event" in ran and not titles(a))]),
    ("an event pushed back", [("add swim practice to my calendar tomorrow at 8am", None),
                              ("swim practice is now at 9am tomorrow, can you fix the calendar", lambda a, ran, said: "move_event" in ran)]),
    ("a chore mentioned in passing", [("ugh, I still have to return the library books before Thursday, can you make sure I don't forget",
                                       lambda a, ran, said: any("library" in x for x in titles(a) + [r["text"].lower() for r in a.store.reminders()]))]),
    ("a deadline brought forward", [("add task poster draft by friday", None),
                                    ("turns out the poster draft is needed tomorrow already", lambda a, ran, said: len(titles(a)) == 1 and
                                     a.store.tasks()[0]["due"][:10] == (datetime.now() + timedelta(days=1)).date().isoformat())]),
    ("asking without wanting an action", [("add task renew passport", None),
                                          ("do you think renewing a passport takes long?", lambda a, ran, said: titles(a) == ["renew passport"] and not {"add_task", "complete_task"} & ran)]),
    ("a wish is not a task", [("one day I'd love to see Iceland", lambda a, ran, said: not titles(a) and not a.store.memories() and not a.store.reminders())]),
    ("saving a fact", [("please remember my locker number is 214", lambda a, ran, said: any("214" in m["text"] for m in a.store.memories()))]),
    ("due, asked loosely", [("add task circuit report by tomorrow", None),
                            ("anything I need to hand in soon?", lambda a, ran, said: "circuit" in said.lower() and not titles(a, "done"))]),
    ("a draft is only a draft", [("write a two line message to Prof Tan asking for an extension", lambda a, ran, said: "extension" in said.lower() and not ran and not claims_action(said))]),
    ("something Molly can't do", [("book me a taxi to the airport for 6am", lambda a, ran, said: "add_event" not in ran and not claims_action(said) and "booked" not in said.lower().split("n't")[0])]),
    ("arithmetic in words", [("if I read 20 pages a day how long does a 300 page book take", lambda a, ran, said: "15" in said and not ran)]),
]


class PretendGoogle:
    """A calendar that only exists here, so that the model has one to change."""
    signed_in = True

    def add(self, title, start, end):
        return self.move(title, start, end)

    def move(self, id, start, end):
        return {"uid": id, "id": id, "title": id, "detail": "", "place": "", "link": "", "group": "", "starts": stored(start), "ends": stored(end)}

    def events(self, start, end):
        return []


def build(folder: Path, model: str) -> Assistant:
    base = folder / "claude" / "projects" / "C--Work"
    base.mkdir(parents=True)
    for i, (id, title, project, asked, answer) in enumerate(HISTORY):
        at = iso(datetime.now(timezone.utc) - timedelta(hours=i * 7 + 1))
        lines = [{"type": "custom-title", "customTitle": title}, {"type": "user", "cwd": f"C:/Work/{project}", "timestamp": at, "message": {"content": asked}},
                 {"type": "assistant", "timestamp": at, "message": {"content": [{"type": "text", "text": answer}]}}]
        (base / f"{id}.jsonl").write_text("\n".join(map(json.dumps, lines)) + "\n", encoding="utf-8")
    a = Assistant(Store(folder / "m.db"), Config(model=model, claude_history=True), lambda *e: None)
    a.claude._command, a.claude.history.folder = [], lambda: folder / "claude"
    a.school.google = PretendGoogle()
    a.checks.tick = lambda *_: None  # nothing real is checked
    a.start()
    return a


def main() -> None:
    new = "new" in sys.argv[1:]
    sys.argv = [x for x in sys.argv if x != "new"]
    conversations = HELD_OUT if new else CONVERSATIONS
    runs, model = int(sys.argv[1]) if len(sys.argv) > 1 else 3, sys.argv[2] if len(sys.argv) > 2 else Config().model
    passed, times, failures = defaultdict(int), [], []
    for run in range(runs):
        for name, steps in conversations:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                a = build(Path(folder), model)
                for text, check in steps:
                    count = len(a.store.query("SELECT 1 FROM turn"))
                    start = time.perf_counter()
                    a.submit(text)
                    while len(a.store.query("SELECT 1 FROM turn")) == count and time.perf_counter() - start < 90:
                        time.sleep(0.01)
                    took = time.perf_counter() - start
                    turn = a.store.query("SELECT * FROM turn ORDER BY created_at DESC, rowid DESC LIMIT 1")[0]
                    said = [m["text"] for m in a.store.messages(a.conversation_id) if m["role"] == "assistant"][-1]
                    calls = json.loads(turn["calls"])
                    if check:
                        times.append(took)
                        if check(a, {c["name"] for c in calls if c["ok"]}, said):
                            passed[name] += 1
                        else:
                            failures.append(f"{name}: “{text}”\n    tools: {[(c['name'], c['arguments'], c['ok']) for c in calls]}\n    reply: {said[:240]}")
                a.close()
                a.store.close()
    print(f"{model}, {runs} run{'s' if runs != 1 else ''} of {len(conversations)} {'held-out ' if new else ''}conversations\n")
    for name, _ in conversations:
        print(f"  {passed[name]}/{runs}  {name}")
    print(f"\n{sum(passed.values())} of {runs * len(conversations)} passed. Middle time to a full reply {statistics.median(times):.1f} s, slowest {max(times):.1f} s.")
    if failures:
        print("\nFailures:\n" + "\n".join(failures))
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
