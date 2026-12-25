"""How Molly talks. The rest of the app needs only guidance()."""
from __future__ import annotations

from .config import Config
from .store import Store

MODES = ("casual", "work", "motivation")


class Persona:
    def __init__(self, store: Store, config: Config):
        self.store, self.config = store, config

    def guidance(self, request: str) -> str:
        """Style notes for the language model, suited to what `request` is about. Empty when no style is in use.

        It says how to write, never what is true: no names, facts or sentences from anyone's chats.
        """
        return ""
