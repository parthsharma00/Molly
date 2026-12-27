"""Claude Code on this computer: find past sessions, see live ones, and run new ones.

Reading. Sessions are stored as ~/.claude/projects/<project>/<session>.jsonl. Anthropic
documents the place but not the format, which can change in any release, so every field is
optional here and anything unrecognised is skipped. Whether a session is live comes from
`claude agents --json`, the supported way to ask. Nothing is changed in those files.

Running. Sessions Molly starts use `claude -p` with the Claude subscription. Anything that
would bill an API account is removed from the environment, the sign-in is checked first,
and a run stops if it reports another way of paying or reaches the plan's limit.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .control import StopControl
from .integrations import Integration, State, Status
from .store import Store, iso, now_iso, parse_iso
from .tools import Result, Tool, ToolError
from .when import friendly

log = logging.getLogger(__name__)
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
TEXT_LIMIT, RESULT_LIMIT, LINE_LIMIT = 2000, 200, 20_000_000
LIST_LENGTH, REVIEW_ROUNDS = 8, 2
WEB = "web:"  # starts the id of a conversation from a Claude.ai export
EXPORT_LIMIT = 2_000_000_000  # bytes, unpacked
WATCH_S, LONG_MIN = 60, 10  # how often to look, and how long a session must have worked to be worth a notice
SUMMARY_CHARS = 14_000  # of a session, for the local model
# Each of these would make Claude Code bill an API account instead of the subscription.
PAID = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY", "AWS_BEARER_TOKEN_BEDROCK")
_TAGS = re.compile(r"<(system-reminder|command-[\w-]+|local-command-[\w-]+|task-notification|ide_\w+)[^>]*>.*?</\1>", re.S)


def config_folder() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def clean_environment() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in PAID}
    for key in list(env):  # Molly may itself have been started from inside a Claude session
        if key.upper().startswith(("CLAUDECODE", "CLAUDE_CODE_")) and key.upper() != "CLAUDE_CODE_GIT_BASH_PATH":
            del env[key]
    return env


def _text(content: Any) -> str:
    """The words in a message, without tool calls, attachments or notes the app added."""
    if isinstance(content, list):
        content = "\n".join(b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
    return " ".join(_TAGS.sub(" ", content).split()) if isinstance(content, str) else ""


def _utc(at: Any) -> str:
    try:
        return iso(datetime.fromisoformat(at))
    except (TypeError, ValueError):
        return ""


def _project(cwd: str) -> str:
    parts = re.split(r"[\\/]", cwd.rstrip("\\/"))
    if ".claude" in parts and "worktrees" in parts:  # a separate copy of a project
        parts = parts[:parts.index(".claude")]
    return parts[-1] if parts else cwd


class History:
    """A small index of the stored sessions, in Molly's own database. Only new lines are read each time."""

    def __init__(self, store: Store, folder: Callable[[], Path] = config_folder):
        self.store, self.folder = store, folder
        self._lock = threading.Lock()

    def files(self) -> list[Path]:
        found = []
        for path in (self.folder() / "projects").glob("*/*.jsonl"):
            try:
                found.append((path.stat().st_mtime, path))
            except OSError:
                continue
        return [p for _, p in sorted(found, reverse=True)]

    def refresh(self, stop: Callable[[], bool] = lambda: False, newest: int | None = None) -> None:
        with self._lock:
            files = self.files()
            for path in files[:newest]:
                if stop():
                    return
                try:
                    self._read(path)
                except (OSError, ValueError) as exc:
                    log.warning("Skipped a Claude session file: %s", exc)
            if newest is None:
                kept = {p.stem for p in files}
                for row in self.store.query("SELECT id FROM claude_session WHERE id NOT LIKE 'web:%'"):
                    if row["id"] not in kept:
                        self._forget(row["id"])

    def clear(self) -> None:
        with self._lock, self.store.transaction():
            self.store.db.execute("DELETE FROM claude_session")
            self.store.db.execute("DELETE FROM claude_fts")

    def import_export(self, path: str) -> int:
        """Add the conversations from a Claude.ai data export. Raises ValueError in words for the user."""
        try:
            if zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as z:
                    name = next((n for n in z.namelist() if n.rsplit("/", 1)[-1] == "conversations.json"), None)
                    if not name or z.getinfo(name).file_size > EXPORT_LIMIT:
                        raise ValueError("That ZIP has no Claude.ai conversations in it." if not name else "That export is too large to read.")
                    found = json.loads(z.read(name))
            else:
                found = json.loads(Path(path).read_bytes())
        except (OSError, zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("I couldn't read that file. Choose the ZIP that Claude.ai sent you.") from None
        added = 0
        for chat in found if isinstance(found, list) else []:
            if not isinstance(chat, dict) or not chat.get("uuid") or not isinstance(chat.get("chat_messages"), list):
                continue
            id, words = f"{WEB}{chat['uuid']}", []
            s = {"id": id, "path": "", "read_to": 0, "project": "Claude.ai", "title": str(chat.get("name") or "")[:120], "first_text": "", "last_text": "",
                 "started_at": "", "last_at": "", "messages": 0, "results": "[]"}
            for m in chat["chat_messages"]:
                if isinstance(m, dict):
                    self._entry(s, {"type": "user" if m.get("sender") == "human" else "assistant", "timestamp": _utc(m.get("created_at")),
                                    "message": {"content": _text(m.get("content")) or m.get("text")}}, [], words)
            if not s["messages"]:
                continue
            with self._lock, self.store.transaction():
                self._forget(id)
                self.store.db.execute(f"INSERT INTO claude_session ({','.join(s)}) VALUES ({','.join('?' * len(s))})", list(s.values()))
                self.store.db.executemany("INSERT INTO claude_fts VALUES (?,?,?,?)", words)
            added += 1
        if not added:
            raise ValueError("I found no conversations in that file.")
        return added

    def words(self, id: str, limit: int) -> str:
        """What was said, for a summary: the start, and as much of the end as fits."""
        said = [f"{'User' if r['role'] == 'user' else 'Claude'}: {r['text'][:900]}" for r in
                self.store.query("SELECT text, role FROM claude_fts WHERE session_id=? ORDER BY rowid", (id,))]
        start, end, size = said[:3], [], sum(map(len, said[:3]))
        for line in reversed(said[3:]):
            if (size := size + len(line)) > limit:
                end.append("(...)")
                break
            end.append(line)
        return "\n".join(start + end[::-1])

    def _forget(self, id: str) -> None:
        with self.store.transaction():
            self.store.db.execute("DELETE FROM claude_session WHERE id=?", (id,))
            self.store.db.execute("DELETE FROM claude_fts WHERE session_id=?", (id,))

    def _read(self, path: Path) -> None:
        id, size = path.stem, path.stat().st_size
        rows = self.store.query("SELECT * FROM claude_session WHERE id=?", (id,))
        if rows and rows[0]["read_to"] > size:  # rewritten, so start again
            self._forget(id)
            rows = []
        s = rows[0] if rows else {"id": id, "path": str(path), "read_to": 0, "project": "", "title": "", "first_text": "",
                                  "last_text": "", "started_at": "", "last_at": "", "messages": 0, "results": "[]"}
        if s["read_to"] == size:
            return
        results, words = json.loads(s["results"]), []
        with open(path, "rb") as f:
            f.seek(s["read_to"])
            for line in f:
                if not line.endswith(b"\n"):  # still being written
                    break
                s["read_to"] += len(line)
                if len(line) > LINE_LIMIT or not re.search(rb'"type":\s*"(?:user|assistant|custom-title|agent-name)"', line):
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    self._entry(s, entry, results, words)
        s["path"], s["results"] = str(path), json.dumps(results[-5:], ensure_ascii=False)
        with self.store.transaction():
            self.store.db.execute(f"INSERT OR REPLACE INTO claude_session ({','.join(s)}) VALUES ({','.join('?' * len(s))})", list(s.values()))
            self.store.db.executemany("INSERT INTO claude_fts VALUES (?,?,?,?)", words)

    @staticmethod
    def _entry(s: dict[str, Any], entry: dict[str, Any], results: list, words: list) -> None:
        kind = entry.get("type")
        if kind == "custom-title" or (kind == "agent-name" and not s["title"]):
            s["title"] = str(entry.get("customTitle") or entry.get("agentName") or s["title"])[:120]
            return
        if kind not in ("user", "assistant") or entry.get("isSidechain") or entry.get("isMeta") or entry.get("isCompactSummary"):
            return
        at = entry.get("timestamp") if isinstance(entry.get("timestamp"), str) else ""
        s["project"] = s["project"] or (_project(entry["cwd"]) if isinstance(entry.get("cwd"), str) else "")
        s["started_at"] = s["started_at"] or at
        s["last_at"] = max(s["last_at"], at)
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                results.append({"ok": not block.get("is_error"), "text": _text(block.get("content"))[:RESULT_LIMIT]})
        if text := _text(content)[:TEXT_LIMIT]:
            s["messages"] += 1
            if kind == "user":
                s["first_text"] = s["first_text"] or text[:300]
            s["last_text"] = f"{'You' if kind == 'user' else 'Claude'}: {text[:300]}"
            words.append((text, s["id"], kind, at))

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.store.query("SELECT * FROM claude_session WHERE messages>0 ORDER BY last_at DESC LIMIT ?", (limit,))

    def count(self) -> int:
        return self.store.query("SELECT COUNT(*) n FROM claude_session WHERE messages>0")[0]["n"]

    def get(self, id: str) -> dict[str, Any] | None:
        rows = self.store.query("SELECT * FROM claude_session WHERE id=?", (id,))
        return rows[0] if rows else None

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        words = re.findall(r"\w+", query)
        if not words:
            return []
        for join in (" ", " OR "):  # every word first, then any
            rows = self.store.query(
                "SELECT session_id, role, at, snippet(claude_fts, 0, '', '', '…', 24) found FROM claude_fts "
                "WHERE claude_fts MATCH ? ORDER BY rank LIMIT 200", (join.join(f'"{w}"' for w in words),))
            best = {}
            for r in rows:
                best.setdefault(r["session_id"], r)
            if best:
                return [{**s, "found": r["found"], "found_at": r["at"], "found_role": r["role"]}
                        for id, r in list(best.items())[:limit] if (s := self.get(id))]
        return []


def name_of(session: dict[str, Any]) -> str:
    return session["title"] or " ".join(session["first_text"].split()[:9]) or "Untitled session"


class ClaudeCode(Integration):
    id = "claude_code"
    private = True
    can = "list and search your Claude Code sessions on this computer"
    connect = 'Say "yes" or "connect Claude Code" to turn it on. It only reads what is already stored here.'

    def __init__(self, store: Store, config: Config, control: StopControl, on_finish: Callable[[dict[str, Any]], None] = lambda run: None,
                 command: list[str] | None = None, folder: Callable[[], Path] = config_folder):
        self.store, self.config, self.control, self.on_finish = store, config, control, on_finish
        self.history = History(store, folder)
        self._command = command
        self._live: tuple[float, dict[str, dict]] = (0, {})
        self.conversation_id = ""  # set by the assistant before each request
        self._closing = threading.Event()
        self._reader: threading.Thread | None = None
        self.tell: Callable[[str, str], None] = lambda title, detail: None  # a notice that respects quiet hours
        self.summarise: Callable[[str], str] | None = None  # the local model
        self._busy: dict[str, float] = {}  # sessions of the user's that are working, and since when
        self.runner = Runner(self)

    @property
    def command(self) -> list[str] | None:
        if self._command is not None:
            return self._command or None
        exe = shutil.which("claude")
        return [exe] if exe else None

    # Integration
    def status(self) -> Status:
        if not self.config.claude_history:
            return Status(State.NOT_CONFIGURED)
        if not (self.history.folder() / "projects").is_dir():
            return Status(State.UNAVAILABLE, "I can't find any stored Claude Code sessions on this computer.")
        work = "I can also start new ones." if self.config.claude_work else "Starting new sessions is off."
        return Status(State.AVAILABLE, work)

    def start(self) -> None:
        self.runner.recover()
        self.refresh_soon()
        threading.Thread(target=self._watch, name="claude-watch", daemon=True).start()

    def _watch(self) -> None:
        while not self._closing.wait(WATCH_S):
            try:
                self.runner.resume_due()
                self.notice_finished()
            except Exception:
                log.exception("Watching Claude Code failed")

    def notice_finished(self, now: float | None = None) -> None:
        """Tell the user when a session of theirs that had been working for a while stops working."""
        if not (self.config.claude_history and self.config.claude_notices) or self.control.stopped:
            self._busy.clear()
            return
        now = time.time() if now is None else now
        newest = self.history.files()[:1]
        if not self._busy and not (newest and now - newest[0].stat().st_mtime < 300):
            return  # nothing is happening, so don't start Claude Code just to ask
        mine = {r["session_id"] for r in self.store.query("SELECT session_id FROM claude_run WHERE session_id!=''")}
        live = self.live()
        working = {id for id, s in live.items() if s.get("status") == "busy" and id not in mine}
        done = {id: since for id, since in self._busy.items() if id not in working}
        self._busy = {id: self._busy.get(id, now) for id in working}
        done = {id: since for id, since in done.items() if now - since >= LONG_MIN * 60}
        if done:
            self.history.refresh(newest=20)
        for id, since in done.items():
            if s := self.history.get(id):
                after = "It's waiting for you." if id in live else "It has closed."
                self.tell(f"Claude Code finished: {name_of(s)}", f"It worked for about {int((now - since) // 60)} minutes in {s['project'] or 'its folder'}. {after}")

    def refresh_soon(self) -> None:
        if self.config.claude_history and not (self._reader and self._reader.is_alive()):
            self._reader = threading.Thread(target=self._refresh_all, name="claude-index", daemon=True)
            self._reader.start()

    def _refresh_all(self) -> None:
        try:
            self.history.refresh(lambda: self._closing.is_set() or not self.config.claude_history)
        except Exception:
            log.exception("Could not read the Claude Code history")

    def close(self) -> None:
        self._closing.set()
        self.runner.stop_all()
        if self._reader:
            self._reader.join(5)

    def live(self) -> dict[str, dict[str, Any]]:
        """Sessions open right now, by id. Empty if Claude Code can't say."""
        when, known = self._live
        if time.monotonic() - when < 5 or not self.command:
            return known
        try:
            out = subprocess.run([*self.command, "agents", "--json"], capture_output=True, timeout=12, stdin=subprocess.DEVNULL,
                                 creationflags=NO_WINDOW, env=clean_environment()).stdout
            known = {str(s["sessionId"]): s for s in json.loads(out) if isinstance(s, dict) and s.get("sessionId")}
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
            log.info("Live Claude sessions unknown: %s", exc)
            known = {}
        self._live = (time.monotonic(), known)
        return known

    # Tools
    def tools(self) -> list[Tool]:
        which = {"which": "Words from the session's title or project, or its id"}
        run = {"which": "Leave empty for the latest one, or words from its objective"}
        return [
            Tool("list_claude_sessions", "List the user's recent Claude Code sessions on this computer, and which are active now.",
                 self._list, {"only": "'active' for just the ones open now, otherwise empty"}, read_only=True, direct=True),
            Tool("search_claude_sessions", "Search what was said in the user's past Claude Code sessions.", self._search,
                 {"query": "A few keywords"}, ("query",), read_only=True, direct=True),
            Tool("show_claude_session", "Details of one Claude Code session: what it was about and how it ended.", self._show, which,
                 ("which",), read_only=True, direct=True),
            Tool("summarize_claude_session", "Summarise one past Claude Code session.", self._summary, which, ("which",), read_only=True, direct=True),
            Tool("start_claude_work", "Give a coding job to a new Claude Code session. Only when the user asks for Claude to do something.",
                 self.runner.tool_start, {"objective": "The whole job, in the user's words", "project": "The project's name, if stated",
                                          "review": "'yes' only if the user wants a second session to review it"}, ("objective",), direct=True),
            Tool("claude_work_status", "Progress or result of work Molly gave to Claude Code.", self.runner.tool_status, run, read_only=True, direct=True),
            Tool("continue_claude_work", "Give a follow-up instruction to a session Molly started.", self.runner.tool_continue,
                 {**run, "instruction": "What to do next"}, ("instruction",), direct=True),
            Tool("review_claude_work", "Ask a second session to review finished work.", self.runner.tool_review, run, direct=True),
            Tool("stop_claude_work", "Stop a session Molly started.", self.runner.tool_stop, run, direct=True),
            Tool("continue_claude_session", "", self._continue_other, {"which": "", "instruction": ""}, ("which",), read_only=True, offered=False),
        ]

    def switches(self) -> list[Tool]:
        """These work while it is off, which is the point of them."""
        return [Tool("connect_claude_code", "", self._connect, offered=False),
                Tool("connect_claude_work", "", self._connect_work, {"objective": "", "project": "", "review": ""}, offered=False),
                Tool("disconnect_claude_code", "", self._disconnect, offered=False)]

    def _connect(self, source: str) -> str:
        if not (self.history.folder() / "projects").is_dir():
            raise ToolError("I can't find any Claude Code sessions stored on this computer, so there is nothing to connect.")
        self.config.claude_history = True
        self.config.save()
        listing = self._list(source)
        self.refresh_soon()
        return Result(f"Claude Code is connected.\n\n{listing}", listing.entity, listing.items)

    def _connect_work(self, source: str, objective: str = "", project: str = "", review: str = "") -> str:
        self.runner.check_account()
        self.config.claude_history = self.config.claude_work = True
        self.config.save()
        self.refresh_soon()
        return self.runner.tool_start(source, objective, project, review) if objective else "I can now start Claude Code sessions."

    def _disconnect(self, source: str) -> str:
        self.runner.stop_all()
        self.config.claude_history = self.config.claude_work = False
        self.config.save()
        self.history.clear()
        return "Claude Code is disconnected, and I deleted my index of its sessions. The sessions themselves are untouched."

    def _line(self, session: dict[str, Any], live: dict[str, dict]) -> str:
        state = live.get(session["id"])
        when = friendly(session["last_at"]) if session["last_at"] else "date unknown"
        if state:
            when = {"busy": "working now", "idle": "open, waiting for you", "waiting": "open, waiting for you"}.get(str(state.get("status")), "open now")
        mine = self.store.query("SELECT 1 FROM claude_run WHERE session_id=? LIMIT 1", (session["id"],))
        return f"**{name_of(session)}** in {session['project'] or 'an unknown folder'}, {when}{' (started by me)' if mine else ''}"

    def _list(self, source: str, only: str = "") -> str:
        self.history.refresh(newest=20)
        live = self.live()
        recent = [s for s in self.history.recent(200) if s["id"] in live] if only else self.history.recent(LIST_LENGTH)
        total = self.history.count()
        if not recent:
            return Result("No Claude Code sessions are open right now." if only else "Claude Code is connected, but I found no sessions with messages in them.")
        lines = [f"{i}. {self._line(s, live)}" for i, s in enumerate(recent[:LIST_LENGTH], 1)]
        opened = sum(1 for id in live if self.history.get(id))
        head = f"{len(recent)} Claude Code session{'s are' if len(recent) != 1 else ' is'} open:" if only else \
            f"I can see {total} Claude Code session{'s' if total != 1 else ''} on this computer" + (f", {opened} open now" if opened else "") + ". The latest:"
        items = [{"kind": "claude_session", "id": s["id"], "title": name_of(s)} for s in recent[:LIST_LENGTH]]
        return Result(head + "\n" + "\n".join(lines), items[0], items)

    def _search(self, source: str, query: str) -> str:
        self.history.refresh(newest=20)
        rows = self.history.search(query)
        if not rows:
            return f"None of your Claude Code sessions mention '{query}'."
        lines = [f"{i}. **{name_of(s)}** in {s['project'] or 'an unknown folder'}, {friendly(s['found_at']) if s['found_at'] else 'date unknown'}. "
                 f"{'You' if s['found_role'] == 'user' else 'Claude'}: “{s['found']}”" for i, s in enumerate(rows, 1)]
        items = [{"kind": "claude_session", "id": s["id"], "title": name_of(s)} for s in rows]
        return Result(f"Claude Code sessions that mention '{query}':\n" + "\n".join(lines), items[0], items)

    def _find(self, which: str) -> dict[str, Any]:
        self.history.refresh(newest=20)
        if exact := self.history.get(which):
            return exact
        words = set(re.findall(r"\w+", which.lower())) - {"the", "session", "one", "claude", "code", "project"}
        found = [s for s in self.history.recent(200) if words and words <= set(re.findall(r"\w+", f"{name_of(s)} {s['project']}".lower()))]
        if not found:
            raise ToolError(f"I couldn't find a Claude Code session matching '{which}'.")
        return found[0]  # the most recent

    def _show(self, source: str, which: str) -> str:
        s = self._find(which)
        lines = [self._line(s, self.live()) + ".", f"{s['messages']} messages" + (f", started {friendly(s['started_at'])}." if s["started_at"] else ".")]
        if s["first_text"]:
            lines.append(f"It began with: “{s['first_text'][:220]}”")
        if s["last_text"]:
            lines.append(f"The last message, {s['last_text'][:300]}")
        results = json.loads(s["results"])
        if failed := [r for r in results if not r["ok"]]:
            lines.append(f"{len(failed)} of its last {len(results)} tool results was an error." if len(failed) == 1 else
                         f"{len(failed)} of its last {len(results)} tool results were errors.")
        return Result("\n".join(lines), {"kind": "claude_session", "id": s["id"], "title": name_of(s)})

    def _summary(self, source: str, which: str) -> str:
        s = self._find(which)
        words = self.history.words(s["id"], SUMMARY_CHARS)
        if not self.summarise or not words:
            return self._show(source, s["id"])
        said = self.summarise(words)
        return Result(f"**{name_of(s)}** in {s['project'] or 'an unknown folder'}, summarised by your local model:\n\n{said}",
                      {"kind": "claude_session", "id": s["id"], "title": name_of(s)})

    def _continue_other(self, source: str, which: str, instruction: str = "") -> str:
        s = self._find(which)
        if s["id"].startswith(WEB):
            raise ToolError(f"“{name_of(s)}” is from your Claude.ai export, so I can only read it. Open it at claude.ai to continue it.")
        if s["id"] in self.live():
            raise ToolError(f"“{name_of(s)}” is open in Claude Code. I can see it, but I can't type into a session you have open. "
                            "Continue it there, or ask me to start a new one.")
        raise ToolError(f"“{name_of(s)}” is your own session, so I won't add to it. To continue it yourself, run "
                        f"`claude --resume {s['id']}` in its folder. I can start a new session for this if you ask me to.")


class Runner:
    """Runs the sessions Molly starts: a few at a time, each at most once, all of them stoppable."""

    def __init__(self, owner: ClaudeCode):
        self.owner, self.store, self.config = owner, owner.store, owner.config
        self._queue: queue.Queue[str] = queue.Queue()
        self._processes: dict[str, subprocess.Popen] = {}
        self._lock = threading.Lock()
        self._workers: list[threading.Thread] = []
        self._checked = 0.0
        owner.control.subscribe(lambda stopped: (self.stop_all(), self._give_up_waiting()) if stopped else None)

    # Records
    def get(self, id: str) -> dict[str, Any]:
        return self.store.query("SELECT * FROM claude_run WHERE id=?", (id,))[0]

    def _update(self, id: str, **values: Any) -> dict[str, Any]:
        with self.store.lock:
            self.store.db.execute(f"UPDATE claude_run SET {','.join(f'{k}=?' for k in values)} WHERE id=?", [*values.values(), id])
        return self.get(id)

    def _create(self, kind: str, objective: str, folder: str, conversation_id: str, **values: Any) -> dict[str, Any]:
        row = {"id": str(uuid.uuid4()), "kind": kind, "objective": objective, "folder": folder, "status": "queued",
               "conversation_id": conversation_id, "created_at": now_iso(), **values}
        with self.store.lock:
            self.store.db.execute(f"INSERT INTO claude_run ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        return self.get(row["id"])

    def recover(self) -> None:
        """Work cut off when Molly closed is never started again by itself: part of it may be done."""
        with self.store.lock:
            self.store.db.execute("UPDATE claude_run SET status='failed', finished_at=?, result=? WHERE status IN ('queued','running')",
                                  (now_iso(), "Molly closed before this finished. It was not started again, in case part of it is already done."))

    # Carrying on after the plan's limit resets
    def _give_up_waiting(self, id: str = "%") -> None:
        with self.store.lock:
            self.store.db.execute("UPDATE claude_run SET resume_at=NULL WHERE status='limited' AND id LIKE ?", (id,))

    def _wait_for(self, id: str, at: Any) -> str:
        """Remember when to carry on. Returns that in words, or nothing if Claude Code didn't say when the limit resets."""
        if not isinstance(at, (int, float)) or at <= 0:
            return " Ask me to continue it once your limit has reset."
        moment = datetime.fromtimestamp(at, timezone.utc)
        self._update(id, resume_at=iso(moment + timedelta(minutes=2)))
        return f" It resets {friendly(iso(moment))}, and I'll carry on then. Tell me to stop it if you'd rather I didn't."

    def resume_due(self) -> None:
        """Start waiting work again, once. Work that has waited more than a day past its time is left for the user."""
        if self.owner.control.stopped or not self.config.claude_work:
            return
        now = datetime.now(timezone.utc)
        for run in self.store.query("SELECT * FROM claude_run WHERE status='limited' AND resume_at<=? ORDER BY created_at", (iso(now),)):
            self._give_up_waiting(run["id"])  # first, so it can't start twice
            if parse_iso(run["resume_at"]) < now - timedelta(days=1):
                continue
            self.check_account()
            same = {k: run[k] for k in ("parent_id", "review", "round")}
            if run["kind"] == "review" or not run["session_id"]:
                again = self._create(run["kind"], run["objective"], run["folder"], run["conversation_id"], **same)
            else:
                again = self._create("follow_up", "Your plan's limit stopped you partway. Look at what is already done, then finish the job from there. "
                                     f"The job was: {run['objective']}", run["folder"], run["conversation_id"], **{**same, "parent_id": run["id"]}, session_id=run["session_id"])
            self.store.log("claude", f"Carrying on after the plan's limit reset: {run['objective'][:200]}")
            self._submit(again)

    def runs(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.store.query("SELECT * FROM claude_run ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))

    def _find(self, which: str = "") -> dict[str, Any]:
        runs = self.runs(50)
        if not runs:
            raise ToolError("I haven't given Claude Code any work yet.")
        words = set(re.findall(r"\w+", which.lower())) - {"the", "session", "one", "claude", "code", "latest", "last", "work", "it"}
        found = [r for r in runs if r["id"] == which] or [r for r in runs if words <= set(re.findall(r"\w+", r["objective"].lower()))]
        if not found:
            raise ToolError(f"I haven't started any Claude work matching '{which}'.")
        return found[0]

    @staticmethod
    def _about(run: dict[str, Any]) -> dict[str, str]:
        return {"kind": "claude_run", "id": run["id"], "title": run["objective"][:80]}

    # Checks
    def check_account(self) -> None:
        """Only a Claude subscription may pay for this."""
        if time.monotonic() - self._checked < 600 and self._checked:
            return
        if not self.owner.command:
            raise ToolError("Claude Code isn't installed on this computer, so I can't start a session. Get it from claude.com/claude-code.")
        try:
            out = subprocess.run([*self.owner.command, "auth", "status"], capture_output=True, timeout=20, stdin=subprocess.DEVNULL,
                                 creationflags=NO_WINDOW, env=clean_environment()).stdout
            account = json.loads(out)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise ToolError("I couldn't check how Claude Code is signed in, so I didn't start anything.") from exc
        if not account.get("loggedIn"):
            raise ToolError("Claude Code isn't signed in. Open a terminal, run `claude`, and sign in with your Claude account.")
        if account.get("authMethod") != "claude.ai" or not account.get("subscriptionType"):
            raise ToolError("Claude Code is signed in with a paid API account, not a Claude subscription. I won't start work that could cost extra.")
        self._checked = time.monotonic()

    def _folder(self, project: str, objective: str) -> tuple[Path, bool]:
        """Where to work, and whether it is an existing project."""
        if project:
            wanted = re.sub(r"\W+", "", project.lower())
            for s in self.store.query("SELECT DISTINCT path, project FROM claude_session WHERE project!='' ORDER BY last_at DESC"):
                if re.sub(r"\W+", "", s["project"].lower()) == wanted and (folder := self._cwd_of(s["path"])):
                    return folder, True
            raise ToolError(f"I don't know a project called '{project}'. I can use any folder you've opened in Claude Code before, "
                            "or leave the project out and I'll make a new folder.")
        base = Path(self.config.claude_folder or Path.home() / "Documents" / "Molly projects")
        slug = re.sub(r"[^a-z0-9]+", "-", objective.lower()).strip("-")[:40].strip("-") or "project"
        folder, n = base / slug, 2
        while folder.exists():
            folder, n = base / f"{slug}-{n}", n + 1
        return folder, False

    @staticmethod
    def _cwd_of(transcript: str) -> Path | None:
        try:
            with open(transcript, "rb") as f:
                for _, line in zip(range(60), f):
                    try:
                        cwd = json.loads(line).get("cwd")
                    except (ValueError, AttributeError):
                        continue
                    if isinstance(cwd, str):
                        path = Path(cwd)
                        if ".claude" in path.parts:
                            path = Path(*path.parts[:path.parts.index(".claude")])
                        return path if path.is_dir() else None
        except OSError:
            pass
        return None

    # Tools
    def tool_start(self, source: str, objective: str, project: str = "", review: str = "") -> str:
        if not self.config.claude_work:
            raise ToolError('Starting Claude Code sessions is off. Turn it on in Settings > Connections. It uses your Claude plan\'s limits.')
        self.check_account()
        folder, existing = self._folder(project, objective)
        if not existing:
            folder.mkdir(parents=True)
        run = self._create("work", objective, str(folder), self.owner.conversation_id, review=int(review.lower().startswith("y")))
        self._submit(run)
        place = f"a separate copy of {folder.name}" if existing and (folder / ".git").exists() else \
            f"{folder.name}, reading only, because it has no Git history to undo changes with" if existing else str(folder)
        after = " Another session will review it afterwards." if run["review"] else ""
        return Result(f"I've given this to a new Claude Code session: “{objective}”. It's working in {place}.{after} I'll tell you when it finishes.", self._about(run))

    def tool_status(self, source: str, which: str = "") -> str:
        run = self._find(which)
        return Result(describe_run(run), self._about(run))

    def tool_continue(self, source: str, instruction: str, which: str = "") -> str:
        parent = self._find(which)
        if parent["status"] in ("queued", "running"):
            raise ToolError("That session is still working. Wait for it to finish, or stop it first.")
        if not parent["session_id"]:
            raise ToolError("That session never got started, so there is nothing to continue. Ask me to start it again.")
        self.check_account()
        self._give_up_waiting(parent["id"])
        run = self._create("follow_up", instruction, parent["folder"], self.owner.conversation_id, parent_id=parent["id"], session_id=parent["session_id"])
        self._submit(run)
        return Result(f"I've sent that to the same Claude Code session: “{instruction}”. I'll tell you when it finishes.", self._about(run))

    def tool_review(self, source: str, which: str = "") -> str:
        work = self._find(which)
        if work["status"] != "done":
            raise ToolError(f"There's nothing to review yet. {describe_run(work)}")
        self.check_account()
        run = self._review(work)
        return Result("I've asked a second Claude Code session to review it. I'll tell you what it says.", self._about(run))

    def tool_stop(self, source: str, which: str = "") -> str:
        run = self._find(which)
        if run["status"] == "limited" and run["resume_at"]:
            self._give_up_waiting(run["id"])
            return Result(f"Okay, I won't carry on with it: “{run['objective']}”.", self._about(run))
        if run["status"] not in ("queued", "running"):
            return Result(f"It isn't running. {describe_run(run)}", self._about(run))
        self._stop(run["id"])
        return Result(f"Stopped the Claude Code session: “{run['objective']}”. Any files it already changed are still there.", self._about(run))

    # Running
    def _submit(self, run: dict[str, Any]) -> None:
        with self._lock:
            self._queue.put(run["id"])
            self._workers = [w for w in self._workers if w.is_alive()]
            if len(self._workers) < max(1, self.config.claude_parallel):
                worker = threading.Thread(target=self._work, name="claude-run", daemon=True)
                self._workers.append(worker)
                worker.start()

    def _work(self) -> None:
        while True:
            try:
                id = self._queue.get(timeout=5)
            except queue.Empty:
                with self._lock:  # leave only if nothing arrived meanwhile, or that work would wait for nobody
                    if self._queue.empty():
                        self._workers.remove(threading.current_thread())
                        return
                continue
            with self.store.transaction():  # only one worker can take it, and only once
                if self.get(id)["status"] != "queued":
                    continue
                run = self._update(id, status="running", started_at=now_iso())
            try:
                self._run(run)
            except Exception as exc:
                log.exception("A Claude session failed")
                self._finish(id, "failed", f"I couldn't run Claude Code: {exc}")

    def _arguments(self, run: dict[str, Any]) -> list[str]:
        args = ["-p", "--output-format", "stream-json", "--verbose", "--strict-mcp-config"]
        folder = Path(run["folder"])
        if run["session_id"]:
            args += ["--resume", run["session_id"]]
        if run["kind"] == "review":
            return [*args, "--permission-mode", "plan"]
        fresh = run["kind"] == "work"
        if fresh and (folder / ".git").exists():
            args += ["--worktree", f"molly-{run['id'][:8]}"]  # its own copy and branch, so nothing of yours is touched
        elif fresh and any(folder.iterdir()):
            return [*args, "--permission-mode", "plan"]
        return [*args, "--permission-mode", "acceptEdits"]

    def _run(self, run: dict[str, Any]) -> None:
        id, folder = run["id"], Path(run["folder"])
        if not folder.is_dir():
            return self._finish(id, "failed", f"The folder {folder} no longer exists.")
        process = subprocess.Popen([*self.owner.command, *self._arguments(run)], cwd=folder, env=clean_environment(), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        with self._lock:
            self._processes[id] = process
        if self.get(id)["status"] != "running":  # stopped while it was starting
            _kill(process)
        errors: list[bytes] = []
        threading.Thread(target=lambda: errors.append(process.stderr.read()[-2000:]), daemon=True).start()
        timer = threading.Timer(self.config.claude_timeout_min * 60, lambda: self._give_up(id, process))
        timer.daemon = True
        timer.start()
        outcome: tuple[str, str] | None = None
        try:
            try:
                process.stdin.write(run["objective"].encode())
                process.stdin.close()
            except OSError:
                pass  # it ended at once; the reason follows below
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and (outcome := self._event(id, event)):
                    break
        finally:
            timer.cancel()
            if outcome and outcome[0] != "done":
                _kill(process)
            try:
                process.wait(20)
            except subprocess.TimeoutExpired:
                _kill(process)
            with self._lock:
                self._processes.pop(id, None)
        if not outcome:
            detail = b"".join(errors).decode("utf-8", "replace").strip().splitlines()
            outcome = ("failed", f"Claude Code ended without a result.{' It said: ' + detail[-1][:300] if detail else ''}")
        self._finish(id, *outcome)

    def _event(self, id: str, event: dict[str, Any]) -> tuple[str, str] | None:
        """Record progress. Returns (status, result) once the session is over or must be stopped."""
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            source = event.get("apiKeySource")
            if source not in (None, "none"):
                return "failed", f"I stopped it at once, because it would have been billed to an API key ({source}) instead of your Claude plan."
            values = {"session_id": str(event.get("session_id") or "")}
            if event.get("cwd"):
                values["folder"] = str(event["cwd"])  # the separate copy, when one was made
            self._update(id, **values)
        elif kind == "assistant":
            if text := _text((event.get("message") or {}).get("content")):
                self._update(id, progress=text[:500])
        elif kind == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            if info.get("isUsingOverage"):
                return "limited", "Your Claude plan's limit was reached, and carrying on would have used paid extra usage, so I stopped it." + self._wait_for(id, info.get("resetsAt"))
            if info.get("status") == "rejected":
                return "limited", f"Your Claude plan's limit was reached.{self._wait_for(id, info.get('resetsAt'))}"
        elif kind == "system" and event.get("subtype") == "api_retry" and event.get("usage_limit"):
            return "limited", f"Your Claude plan's limit was reached.{self._wait_for(id, (event['usage_limit'] or {}).get('resets_at'))}"
        elif kind == "result":
            text = str(event.get("result") or "").strip()
            if event.get("is_error") or event.get("subtype") != "success":
                if event.get("api_error_status") == 429 or re.search(r"\blimit (?:reached|exceeded)|hit your .*limit", text, re.I):
                    return "limited", text or "Your Claude plan's limit was reached."
                return "failed", text or "; ".join(map(str, event.get("errors") or [])) or f"Claude reported: {event.get('subtype')}"
            denied = event.get("permission_denials") or []
            if denied:
                names = ", ".join(sorted({str(d.get("tool_name", "a tool")) for d in denied if isinstance(d, dict)}))
                text += f"\n\n({len(denied)} step{'s' if len(denied) != 1 else ''} it wanted needed your permission, so they were skipped: {names}.)"
            return "done", text or "It finished without a closing message."
        return None

    def _finish(self, id: str, status: str, result: str) -> None:
        with self.store.transaction():
            if self.get(id)["status"] not in ("queued", "running"):
                return  # already stopped
            run = self._update(id, status=status, result=result, finished_at=now_iso())
        self.store.log("claude", describe_run(run).splitlines()[0][:300], {"folder": run["folder"], "session": run["session_id"]},
                       "ok" if status == "done" else "error")
        self.owner.on_finish(run)
        if status == "done":
            self._next(run)

    def _next(self, run: dict[str, Any]) -> None:
        """Work, review, fix, review again, then stop: never more than REVIEW_ROUNDS reviews."""
        if run["kind"] in ("work", "follow_up") and run["review"]:
            self._review(run)
        elif run["kind"] == "review" and run["review"] and run["round"] < REVIEW_ROUNDS and wants_changes(run["result"]):
            work = self.get(run["parent_id"])
            self._submit(self._create("follow_up", f"Another session reviewed your work and asked for these changes. Make the ones that are right, "
                                      f"and say which you left and why.\n\n{run['result']}", work["folder"], run["conversation_id"],
                                      parent_id=run["id"], session_id=work["session_id"], review=1, round=run["round"]))

    def _review(self, work: dict[str, Any]) -> dict[str, Any]:
        objective = (f"Review the work in this folder. Do not change anything. The job was: {work['objective'][:3000]}\n\nThe session that did it "
                     f"reported:\n{work['result'][:3000]}\n\nCheck the files themselves. List only real problems, most serious first. End with one line: "
                     "VERDICT: APPROVED or VERDICT: CHANGES NEEDED")
        run = self._create("review", objective, work["folder"], work["conversation_id"], parent_id=work["id"], review=work["review"], round=work["round"] + 1)
        self._submit(run)
        return run

    # Stopping
    def _give_up(self, id: str, process: subprocess.Popen) -> None:
        self._finish(id, "failed", f"I stopped it after {self.config.claude_timeout_min} minutes, the longest a session may run.")
        _kill(process)

    def _stop(self, id: str) -> None:
        self._update(id, status="stopped", finished_at=now_iso(), result="Stopped before it finished.")
        with self._lock:
            process = self._processes.get(id)
        if process:
            _kill(process)

    def stop_all(self) -> None:
        for run in self.store.query("SELECT id FROM claude_run WHERE status IN ('queued','running')"):
            self._stop(run["id"])


def wants_changes(review: str) -> bool:
    verdicts = re.findall(r"VERDICT:\W*(APPROVED|CHANGES)", review, re.I)
    return bool(verdicts) and verdicts[-1].upper() == "CHANGES"


def describe_run(run: dict[str, Any]) -> str:
    what = "The review" if run["kind"] == "review" else f"“{run['objective'].splitlines()[0][:120]}”"
    if run["status"] == "queued":
        return f"{what} is waiting for its turn."
    if run["status"] == "running":
        minutes = int((datetime.now(timezone.utc) - parse_iso(run["started_at"])).total_seconds() // 60)
        latest = f" Its latest update: {run['progress'][:250]}" if run["progress"] else ""
        return f"{what} is still running, {'for under a minute' if not minutes else f'{minutes} minute' + ('s' if minutes != 1 else '')} so far.{latest}"
    word = {"done": "is finished", "failed": "failed", "stopped": "was stopped", "limited": "is on hold"}[run["status"]]
    where = f"\n\nFiles: {run['folder']}" if run["status"] == "done" and run["kind"] != "review" else ""
    return f"{what} {word}.\n\n{run['result'][:1500]}{where}"


def _kill(process: subprocess.Popen) -> None:
    """End a session Molly started, with everything it started."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
    else:
        process.kill()
