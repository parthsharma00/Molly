"""How Molly talks: a writing style learned from the person she is named after, with that person's permission.

Everything is worked out by counting, on this computer, with no model. Only messages and voice notes
that are certainly hers are used. What is kept is numbers and short descriptions, never a message, and
it is separate from the facts in `memory`. The assistant itself needs only guidance().
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any, Callable

from .config import Config
from .control import Token
from .habits import Habits
from .store import Store, now_iso
from .whatsapp import erasing

MODES = ("casual", "work", "motivation")
FIELDS = {"tone": "Tone", "length": "Length", "writing": "Capitals and punctuation", "laughter": "Laughter and emoji",
          "greeting": "Greetings", "support": "Warmth", "emoji": "Emoji she may use"}
MOTIVATION = re.compile(r"\b(?:stuck|tired|exhaust\w*|overwhelm\w*|burn(?:t|ed)?[ -]?out|(?:can'?t|cannot|can not) (?:start|focus|cope|do (?:this|it)|get (?:started|going))"
                        r"|unmotivated|motivat\w+|procrastinat\w*|giv(?:e|ing) up|stress\w*|anxious|hopeless|pep talk|encourage\w*|struggling)\b", re.I)
WORK = re.compile(r"\b(?:e-?mails?|reports?|prof(?:s|essors?)?|lecturers?|clients?|customers?|meetings?|cod(?:e|ing)|bugs?|proposals?|presentations?|slides"
                  r"|essays?|assignments?|cover letter|resume|cv|invoices?|linkedin|formal|professional)\b", re.I)
RULES = ("You are an AI assistant named after Molly, not Molly herself. Never claim human experiences or memories of anyone's chats, "
         "and never mention those chats. Facts and tool results always come before style.")
MAX_WORDS = 130
MIN_MESSAGES = 20
BATCH = 2000
# An audio file that isn't a voice note could be anyone, or a song, so it is never certain.
_CERTAIN = "(d.speaker='molly' OR (d.speaker='' AND d.link='named' AND d.kind='voice' AND m.sender=c.molly))"
_UNSURE = "(d.speaker='' AND (d.link<>'named' OR (d.kind='audio' AND m.sender=c.molly)))"


class NotPermitted(Exception):
    """The user has not confirmed that the real Molly agreed."""

    def __init__(self):
        super().__init__("Confirm that she has agreed first.")


class TooLittle(Exception):
    """There isn't enough of her writing to learn from."""


def mode_for(request: str) -> str:
    request = request.replace("\u2019", "'")
    return "motivation" if MOTIVATION.search(request) else "work" if WORK.search(request) else "casual"


class Persona:
    def __init__(self, store: Store, config: Config):
        self.store, self.config = store, config

    # Permission, and who she is
    @property
    def permission(self) -> str:
        """When the user confirmed that she agreed, or empty."""
        return self.store.get_meta("persona_permission") or ""

    def permit(self, agreed: bool) -> None:
        self.store.set_meta("persona_permission", now_iso() if agreed else "")

    def _need_permission(self) -> None:
        if not self.permission:
            raise NotPermitted()

    def chats(self) -> list[dict[str, Any]]:
        """Every imported chat, with the people in it and which of them is Molly ('' when nobody is)."""
        rows = self.store.query("SELECT id, name, source, molly FROM wa_chat ORDER BY source, name COLLATE NOCASE")
        for row in rows:
            row["people"] = self.store.query("SELECT sender name, COUNT(*) messages FROM wa_message WHERE chat_id=? AND sender<>'' "
                                             "AND kind<>'system' GROUP BY sender ORDER BY messages DESC", (row["id"],))
        return rows

    def choose(self, chat_id: str, name: str) -> None:
        if name and not self.store.query("SELECT 1 FROM wa_message WHERE chat_id=? AND sender=? LIMIT 1", (chat_id, name)):
            raise ValueError("Nobody in that chat has that name")
        with self.store.transaction():
            self.store.db.execute("UPDATE wa_chat SET molly=? WHERE id=?", (name, chat_id))

    # Voice notes
    def notes(self, certain: bool = True) -> list[dict[str, Any]]:
        """Voice notes that are certainly hers, or the ones the user has to decide about."""
        return self.store.query(
            "SELECT d.*, c.name chat, m.sender, m.sent_at FROM wa_media d JOIN wa_chat c ON c.id=d.chat_id "
            "LEFT JOIN wa_message m ON m.id=d.message_id WHERE d.kind IN ('voice','audio') AND d.state='present' AND c.molly<>'' "
            f"AND {_CERTAIN if certain else _UNSURE} ORDER BY m.sent_at DESC")

    def decide(self, media_id: str, speaker: str) -> None:
        """speaker: molly, other, or empty to undo."""
        if speaker not in ("molly", "other", ""):
            raise ValueError(speaker)
        with self.store.transaction():
            self.store.db.execute("UPDATE wa_media SET speaker=? WHERE id=?", (speaker, media_id))

    def to_transcribe(self) -> list[str]:
        """Ids of her voice notes that have no words yet."""
        return [n["id"] for n in self.notes() if n["transcript_status"] in ("pending", "failed")]

    # The profile
    @property
    def profile(self) -> dict[str, Any] | None:
        """built_at, active, basis (what was counted, and expressions on offer) and styles, or None before anything is learned.

        In a style, each field has the suggestion and, once the user has changed it, their own words. Its
        expressions are only the ones the user ticked or typed.
        """
        rows = self.store.query("SELECT * FROM persona")
        return {**rows[0], "basis": json.loads(rows[0]["basis"]), "styles": json.loads(rows[0]["styles"])} if rows else None

    def learn(self, token: Token, progress: Callable[..., None] = lambda *a: None) -> dict[str, Any]:
        """Count her habits in every chat where she has been picked. What the user edited or ticked stays."""
        self._need_permission()
        names = {r["n"] for r in self.store.query("SELECT DISTINCT sender n FROM wa_message UNION SELECT name FROM wa_chat")}
        habits, chats = Habits(names), self.store.query("SELECT id, molly FROM wa_chat WHERE molly<>''")
        for n, chat in enumerate(chats):
            progress("learning", f"Reading her messages, chat {n + 1} of {len(chats)}", n, len(chats))
            self._count(chat["id"], chat["molly"], habits, token)
        for note in self.notes():
            if note["transcript_status"] == "done":
                habits.add(note["transcript"], (note["sent_at"] or note["id"])[:10], spoken=True)
        if habits.messages < MIN_MESSAGES:
            raise TooLittle(f"Only {habits.messages} messages from her were found, and at least {MIN_MESSAGES} are needed.")
        basis = {"messages": habits.messages, "notes": habits.spoken, "chats": len(chats), "expressions": habits.expressions()}
        with self.store.transaction():
            token.check()
            old = self.profile
            styles = {}
            for style, suggested in habits.describe().items():
                before = old["styles"][style] if old else {"fields": {}, "expressions": []}
                styles[style] = {"expressions": before["expressions"], "fields": {
                    f: {"suggested": text, "edited": before["fields"].get(f, {}).get("edited")} for f, text in suggested.items()}}
            self.store.db.execute("INSERT OR REPLACE INTO persona VALUES (1,?,?,?,?)", (
                now_iso(), old["active"] if old else 1, json.dumps(basis, ensure_ascii=False), json.dumps(styles, ensure_ascii=False)))
        self.store.log("action", "Learned a writing style for Molly's replies")
        return self.profile

    def _count(self, chat_id: str, molly: str, habits: Habits, token: Token) -> None:
        place, run, last = ("", -1), 0, None
        while rows := self.store.query("SELECT sent_at, position, sender, kind, text FROM wa_message WHERE chat_id=? AND (sent_at, position) > (?,?) "
                                       "ORDER BY sent_at, position LIMIT ?", (chat_id, *place, BATCH)):
            token.check()
            for row in rows:
                if row["kind"] == "system":
                    continue
                at = datetime.fromisoformat(row["sent_at"])
                if run and (row["sender"] != molly or at - last > timedelta(minutes=5)):
                    habits.turn(run)
                    run = 0
                if row["sender"] == molly:
                    run, last = run + 1, at
                    if row["text"] and row["kind"] != "share":  # captions are hers, forwarded posts aren't
                        habits.add(row["text"], row["sent_at"][:10])
            place = (rows[-1]["sent_at"], rows[-1]["position"])
        if run:
            habits.turn(run)

    def _change(self, style: str, change: Callable[[dict[str, Any]], None]) -> None:
        with self.store.transaction():
            if profile := self.profile:
                change(profile["styles"][style])
                self.store.db.execute("UPDATE persona SET styles=?", (json.dumps(profile["styles"], ensure_ascii=False),))

    def edit(self, style: str, field: str, text: str | None) -> None:
        """Put the user's words in a field. None goes back to the suggestion."""
        if field not in FIELDS:
            raise ValueError(field)
        text = " ".join(text.split()) if text is not None else None

        def change(s: dict[str, Any]) -> None:
            s["fields"][field]["edited"] = None if text == s["fields"][field]["suggested"] else text
        self._change(style, change)

    def tick(self, style: str, expression: str, on: bool) -> None:
        """Let Molly use an expression in one style, whether it was offered or typed by the user."""
        expression = " ".join(expression.split())
        self._change(style, lambda s: s.update(expressions=[e for e in s["expressions"] if e != expression] + [expression] * (on and bool(expression))))

    def set_active(self, on: bool) -> None:
        with self.store.transaction():
            self.store.db.execute("UPDATE persona SET active=?", (int(on),))

    def delete(self) -> None:
        with erasing(self.store):
            self.store.db.execute("DELETE FROM persona")
        self.store.log("action", "Deleted the learned writing style")

    # What the language model is told
    def text(self, style: str) -> str:
        """Exactly what the model is told in one style, or empty before anything is learned. Cut to MAX_WORDS, never losing the rules."""
        if not (profile := self.profile):
            return ""
        chosen = profile["styles"][style]
        value = {f: v["suggested"] if v["edited"] is None else v["edited"] for f, v in chosen["fields"].items()}
        parts = [f"{FIELDS[f]}: {value[f].rstrip('.')}." for f in FIELDS if f != "emoji" and value[f]]
        if chosen["expressions"]:
            parts.append(f"Now and then, where it fits, say: {', '.join(chosen['expressions'])}.")
        parts.append(f"Emoji, at most one: {value['emoji']}" if value["emoji"] else "No emoji.")
        words = f"How to write. {' '.join(parts)}".split()
        room = MAX_WORDS - len(RULES.split())
        return " ".join(words[:room]) + f"\n{RULES}"

    def guidance(self, request: str) -> str:
        """Style notes for the language model, suited to what `request` is about. Empty when no style is in use.

        It says how to write, never what is true: no names, facts or sentences from anyone's chats.
        """
        if not self.permission or not (profile := self.profile) or not profile["active"]:
            return ""
        return self.text(mode_for(request))
