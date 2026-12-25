"""How well the local language model handles requests that the exact commands don't. Not part of the test suite.

    .venv\\Scripts\\python.exe tests\\evaluate_model.py [runs] [model]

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
    a.start()
    return a


def main() -> None:
    runs, model = int(sys.argv[1]) if len(sys.argv) > 1 else 3, sys.argv[2] if len(sys.argv) > 2 else Config().model
    passed, times, failures = defaultdict(int), [], []
    for run in range(runs):
        for name, steps in CONVERSATIONS:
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
    print(f"{model}, {runs} run{'s' if runs != 1 else ''} of {len(CONVERSATIONS)} conversations\n")
    for name, _ in CONVERSATIONS:
        print(f"  {passed[name]}/{runs}  {name}")
    print(f"\n{sum(passed.values())} of {runs * len(CONVERSATIONS)} passed. Middle time to a full reply {statistics.median(times):.1f} s, slowest {max(times):.1f} s.")
    if failures:
        print("\nFailures:\n" + "\n".join(failures))
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
