"""How Molly talks: a writing style learned from the person she is named after, with that person's permission.

Everything is worked out by counting, on this computer, with no model. Only messages and voice notes
that are certainly hers are used. What is kept is numbers and short descriptions, never a message, and
it is separate from the facts in `memory`. The assistant itself needs only guidance().
"""
from __future__ import annotations

from typing import Any

from .config import Config
from .store import Store, now_iso

MODES = ("casual", "work", "motivation")
# An audio file that isn't a voice note could be anyone, or a song, so it is never certain.
_CERTAIN = "(d.speaker='molly' OR (d.speaker='' AND d.link='named' AND d.kind='voice' AND m.sender=c.molly))"
_UNSURE = "(d.speaker='' AND (d.link<>'named' OR (d.kind='audio' AND m.sender=c.molly)))"


class NotPermitted(Exception):
    """The user has not confirmed that the real Molly agreed."""

    def __init__(self):
        super().__init__("Confirm that she has agreed first.")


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

    def guidance(self, request: str) -> str:
        """Style notes for the language model, suited to what `request` is about. Empty when no style is in use.

        It says how to write, never what is true: no names, facts or sentences from anyone's chats.
        """
        return ""
