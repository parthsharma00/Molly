"""School: what is due, what changed, and what to work on."""
from __future__ import annotations

from .checks import Checks
from .config import Config
from .integrations import Integration
from .store import Store


class School:
    def __init__(self, store: Store, config: Config, checks: Checks):
        self.store, self.config, self.checks = store, config, checks

    def services(self) -> list[Integration]:
        return []
