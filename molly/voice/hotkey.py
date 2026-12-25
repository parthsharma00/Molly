"""Hold a key (Alt by default) to talk, anywhere in Windows.

This polls the key state instead of installing a keyboard hook, so it sees no
typed text and cannot slow the keyboard down. Alt still works normally: a short
press, or Alt with any other key or a click (Alt+Tab, Alt+F4), is left alone.
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from typing import Callable

from ..config import Config

log = logging.getLogger(__name__)
# config value: (name shown to the user, virtual key codes)
TALK_KEYS = {
    "alt": ("Alt", (0xA4, 0xA5)), "left_alt": ("Left Alt", (0xA4,)), "right_alt": ("Right Alt", (0xA5,)),
    "right_ctrl": ("Right Ctrl", (0xA3,)), "right_shift": ("Right Shift", (0xA1,)),
    "f8": ("F8", (0x77,)), "f9": ("F9", (0x78,)), "f10": ("F10", (0x79,)), "pause": ("Pause", (0x13,)),
}
GENERIC = {0xA4: 0x12, 0xA5: 0x12, 0xA3: 0x11, 0xA1: 0x10}  # Windows also reports these for the keys above
MASK_KEY = 0xE8  # unassigned; tapping it stops Windows opening the app menu when Alt is released
POLL_S = 0.015


def talk_key(config: Config) -> tuple[str, tuple[int, ...]]:
    return TALK_KEYS.get(config.ptt_key, TALK_KEYS["alt"])


def _is_down(vk: int) -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


def _tap_mask_key() -> None:
    ctypes.windll.user32.keybd_event(MASK_KEY, 0, 0, 0)
    ctypes.windll.user32.keybd_event(MASK_KEY, 0, 2, 0)


class PushToTalk(threading.Thread):
    """Calls on_press when a hold begins, then on_release(cancelled) when it ends."""

    def __init__(self, config: Config, on_press: Callable[[], None], on_release: Callable[[bool], None],
                 is_down: Callable[[int], bool] = _is_down, mask: Callable[[], None] = _tap_mask_key,
                 clock: Callable[[], float] = time.monotonic):
        super().__init__(name="push-to-talk", daemon=True)
        self.config, self.on_press, self.on_release = config, on_press, on_release
        self._is_down, self._mask, self._clock = is_down, mask, clock
        self._quit = threading.Event()
        self._state = "idle"  # idle | armed | talking | ignored
        self._since = 0.0

    def run(self) -> None:
        while not self._quit.wait(POLL_S):
            try:
                self.poll()
            except Exception:
                log.exception("Push to talk failed")

    def close(self) -> None:
        self._quit.set()

    def _other_key(self, first: int) -> bool:
        keys = talk_key(self.config)[1]
        skip = {MASK_KEY, *keys, *(GENERIC.get(vk) for vk in keys)}
        return any(self._is_down(vk) for vk in range(first, 0xFF) if vk not in skip)

    def poll(self) -> None:
        keys = talk_key(self.config)[1]
        held = self.config.push_to_talk and any([self._is_down(vk) for vk in keys])
        now = self._clock()
        if self._state == "talking":
            if not held:
                self._state = "idle"
                self.on_release(False)
            elif self._other_key(0x08):  # keyboard only: clicking while talking is fine
                self._state = "ignored"
                self.on_release(True)
            elif now - self._since > self.config.max_recording_s:
                self._state = "ignored"
                self.on_release(False)
        elif not held:
            self._state = "idle"
        elif self._state == "idle":
            self._state, self._since = "ignored" if self._other_key(0x01) else "armed", now
        elif self._state == "armed":
            if self._other_key(0x01):
                self._state = "ignored"
            elif (now - self._since) * 1000 >= self.config.ptt_hold_ms:
                self._state, self._since = "talking", now
                if 0xA4 in keys or 0xA5 in keys:
                    self._mask()
                self.on_press()
