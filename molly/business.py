"""Business: ads, the sales spreadsheet and the website. Nothing here changes ad spending without approval."""
from __future__ import annotations

from .checks import Checks
from .config import Config
from .integrations import Integration, Planned
from .store import Store


class Business:
    def __init__(self, store: Store, config: Config, checks: Checks):
        self.store, self.config, self.checks = store, config, checks

    def services(self) -> list[Integration]:
        return [Planned("meta_ads", "report on your ads"), Planned("spreadsheet", "read your business spreadsheet"),
                Planned("website", "report on your website's orders and visitors")]

    def daily_lines(self) -> list[str]:
        """For the morning briefing. Empty when nothing is connected."""
        return []
