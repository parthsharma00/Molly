"""Hold a key (Alt by default) to talk, anywhere in Windows, and find what a key sends.

This polls the key state instead of installing a keyboard hook, so it sees no
typed text and cannot slow the keyboard down. Alt still works normally: a short
press, or Alt with any other key or a click (Alt+Tab, Alt+F4), is left alone.
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

from ..config import Config

log = logging.getLogger(__name__)
# config value: (name shown to the user, virtual key codes). "vk:NN" is any other key found with KeyFinder
TALK_KEYS = {
    "alt": ("Alt", (0xA4, 0xA5)), "f8": ("F8", (0x77,)), "f6": ("F6", (0x75,)), "f7": ("F7", (0x76,)),
    "f9": ("F9", (0x78,)), "f10": ("F10", (0x79,)), "f11": ("F11", (0x7A,)), "f12": ("F12", (0x7B,)),
    "right_ctrl": ("Right Ctrl", (0xA3,)), "caps_lock": ("Caps Lock", (0x14,)), "pause": ("Pause", (0x13,)),
    "scroll_lock": ("Scroll Lock", (0x91,)), "left_alt": ("Left Alt", (0xA4,)),
    "right_alt": ("Right Alt", (0xA5,)), "right_shift": ("Right Shift", (0xA1,)),
}
KEY_NOTES = {
    "alt": "A quick press and Alt shortcuts still work.",
    "f8": "Recommended: few apps use it. On some laptops the top row also needs Fn.",
    "f6": "Browsers use F6 for the address bar, and will still get it.",
    "f7": "Browsers and Word use F7, and will still get it.",
    "f9": "Some apps use F9, and will still get it.",
    "f10": "F10 opens the menu in many apps.",
    "f11": "F11 switches full screen in most apps.",
    "f12": "F12 opens developer tools in browsers and Save As in Office.",
    "right_ctrl": "A quick press and Ctrl shortcuts still work.",
    "caps_lock": "A quick press still switches capitals. After talking, Molly switches them back.",
    "pause": "Some keyboards report Pause as let go at once. Check it with Find my key.",
    "scroll_lock": "A quick press still works. Excel uses it. After talking, Molly switches it back.",
    "right_alt": "Some keyboard layouts use Right Alt to type symbols.",
    "right_shift": "Holding it for long can turn on Windows Filter Keys.",
}
SCAN = {0x14: 0x3A, 0x91: 0x46}  # keys that switch something on each press, with their scan codes
GENERIC = {0xA4: 0x12, 0xA5: 0x12, 0xA3: 0x11, 0xA1: 0x10}  # Windows also reports these for the keys above
MASK_KEY = 0xE8  # unassigned; tapping it stops Windows opening the app menu when Alt is released
POLL_S = 0.015


def key_name(vk: int) -> str:
    """What this keyboard calls a key."""
    for name, codes in TALK_KEYS.values():
        if codes == (vk,):
            return name
    user32 = ctypes.windll.user32
    scan = user32.MapVirtualKeyW(vk, 4)  # 4: keep the extended prefix
    buffer = ctypes.create_unicode_buffer(64)
    bits = (scan & 0xFF) << 16 | (1 << 24 if scan > 0xFF else 0)
    return buffer.value if scan and user32.GetKeyNameTextW(bits, buffer, 64) else f"key 0x{vk:02X}"


def talk_key(config: Config) -> tuple[str, tuple[int, ...]]:
    kind, _, number = config.ptt_key.partition(":")
    if kind == "vk" and number.isdigit() and 0x07 < int(number) < 0xFF:
        return key_name(int(number)), (int(number),)
    return TALK_KEYS.get(config.ptt_key, TALK_KEYS["alt"])


def key_value(vk: int) -> str:
    """The config value for a key."""
    for value, (_, codes) in TALK_KEYS.items():
        if codes == (vk,):
            return value
    return f"vk:{vk}"


def _is_down(vk: int) -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


def _tap(vk: int) -> None:
    ctypes.windll.user32.keybd_event(vk, SCAN.get(vk, 0), 0, 0)
    ctypes.windll.user32.keybd_event(vk, SCAN.get(vk, 0), 2, 0)


def _tap_mask_key() -> None:
    _tap(MASK_KEY)


class PushToTalk(threading.Thread):
    """Calls on_press when a hold begins, then on_release(cancelled) when it ends."""

    def __init__(self, config: Config, on_press: Callable[[], None], on_release: Callable[[bool], None],
                 is_down: Callable[[int], bool] = _is_down, mask: Callable[[], None] = _tap_mask_key,
                 clock: Callable[[], float] = time.monotonic, tap: Callable[[int], None] = _tap):
        super().__init__(name="push-to-talk", daemon=True)
        self._tap, self._restore = tap, 0  # a switching key to tap again after talking
        self.paused = False  # while the user is choosing a key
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
        held = self.config.push_to_talk and not self.paused and any([self._is_down(vk) for vk in keys])
        now = self._clock()
        if not held and self._restore:
            vk, self._restore = self._restore, 0
            self._tap(vk)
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
                if keys[0] in SCAN:
                    self._restore = keys[0]
                self.on_press()


# Finding out what a key sends
TYPING = {0x08, 0x09, 0x0D, 0x10, 0x11, 0x1B, 0x20, *range(0x21, 0x29), 0x2D, 0x2E, *range(0x30, 0x5D),
          *range(0x60, 0x70), 0xA0, 0xA2, *range(0xBA, 0xE0)}
FIND_S = 8


@dataclass
class Found:
    value: str  # the config value to use, or empty when this can't be the talk key
    text: str


class KeyFinder:
    """Watches for one press, the same way push to talk does. Call poll() often until it returns.

    `other` holds anything Windows received by another route, which push to talk can't watch.
    """

    def __init__(self, is_down: Callable[[int], bool] = _is_down, clock: Callable[[], float] = time.monotonic,
                 name: Callable[[int], str] = key_name):
        self._is_down, self._clock, self._name = is_down, clock, name
        self.other: list[str] = []
        self.scan = ""  # filled in from raw input when it is seen
        self._ignore = {vk for vk in range(0x07, 0xFF) if is_down(vk)}  # already held, such as Enter
        self._vk, self._since = 0, clock()

    def poll(self) -> Found | None:
        now = self._clock()
        if self._vk:
            if not self._is_down(self._vk):
                return self._result(now - self._since, released=True)
            return self._result(now - self._since, released=False) if now - self._since > FIND_S else None
        down = [vk for vk in range(0x07, 0xFF) if self._is_down(vk)]
        self._ignore &= set(down)
        new = [vk for vk in down if vk not in self._ignore]
        if new:  # prefer the key itself over the generic Shift, Ctrl or Alt reported with it
            self._vk, self._since = next((vk for vk in new if vk not in GENERIC.values()), new[0]), now
            return None
        if now - self._since < FIND_S:
            return None
        if self.other:
            return Found("", f"Windows received {'; '.join(dict.fromkeys(self.other))}, but not as a key that can be "
                             "seen being held and let go, so it can't be the talk key. F8 is a good choice.")
        return Found("", "Windows received nothing, so this key can't be used. A key like Fn is often handled inside "
                         "the keyboard. F8 is a good choice.")

    def _result(self, held: float, released: bool) -> Found:
        name = self._name(self._vk)
        got = f"Windows received {name} (code 0x{self._vk:02X}{self.scan})."
        if not released:
            return Found("", f"{got} It never reported it being let go, so it can't be used.")
        if held < 0.4:
            return Found("", f"{got} It was let go after {held:.2f} seconds. Try again and hold it for a second. If "
                             "you did, this keyboard can't report it being held, so it can't be used.")
        if self._vk in TYPING:
            return Found("", f"{got} You need that key for typing, so choose another.")
        value = key_value(self._vk)
        note = KEY_NOTES.get(value, "Apps in front will still receive it.")
        return Found(value, f"{got} Holding it and letting go were both seen, so it can be used. {note}")


class _Device(ctypes.Structure):
    _fields_ = [("usage_page", wintypes.USHORT), ("usage", wintypes.USHORT), ("flags", wintypes.DWORD),
                ("target", wintypes.HWND)]


class _Header(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("size", wintypes.DWORD), ("device", wintypes.HANDLE),
                ("wparam", wintypes.WPARAM)]


WM_INPUT = 0x00FF
# keyboards, media keys, power keys, and the maker's own buttons
USAGES = ((0x01, 0x06), (0x0C, 0x01), (0x01, 0x80), (0xFF00, 0x01))


def watch_raw_input(hwnd: int | None) -> bool:
    """Send this window raw key input, or stop when hwnd is None. Only used while finding a key."""
    devices = (_Device * len(USAGES))(*[
        _Device(page, usage, 0x100 if hwnd else 0x1, hwnd) for page, usage in USAGES])  # 0x100: even in the background
    return bool(ctypes.windll.user32.RegisterRawInputDevices(devices, len(USAGES), ctypes.sizeof(_Device)))


def read_raw_input(handle: int) -> bytes:
    get = ctypes.windll.user32.GetRawInputData
    get.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(wintypes.UINT), wintypes.UINT]
    size = wintypes.UINT(0)
    header = ctypes.sizeof(_Header)
    get(handle, 0x10000003, None, ctypes.byref(size), header)
    buffer = ctypes.create_string_buffer(size.value)
    get(handle, 0x10000003, buffer, ctypes.byref(size), header)
    return buffer.raw


def describe_raw(data: bytes) -> tuple[str, str]:
    """(scan code text for a keyboard key, description of anything else) from one raw input packet."""
    start = ctypes.sizeof(_Header)
    if len(data) < start + 8:
        return "", ""
    if int.from_bytes(data[:4], "little") == 1:  # keyboard: make code, then flags
        make, flags = (int.from_bytes(data[start + i:start + i + 2], "little") for i in (0, 2))
        return f", scan 0x{make:02X}{' extended' if flags & 2 else ''}", ""
    return "", "a signal from a media or maker's button"


class MakerEvents:
    """HP's own hotkey events (read only). Silently does nothing on other computers."""

    def __init__(self):
        try:
            import comtypes
            import comtypes.client
            comtypes.CoInitialize()
            service = comtypes.client.CoGetObject(r"winmgmts:root\wmi", dynamic=True)
            self._events = service.ExecNotificationQuery("SELECT * FROM hpqBEvnt")
        except Exception as exc:
            log.info("No HP hotkey events to watch: %s", exc)
            self._events = None

    def poll(self) -> str:
        if not self._events:
            return ""
        try:
            event = self._events.NextEvent(0)
            return f"an HP hotkey event ({event.EventID}, {event.EventData})"
        except Exception:  # nothing waiting
            return ""
