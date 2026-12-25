"""Start with Windows: one entry in the current user's Run key, and nothing else."""
from __future__ import annotations

import subprocess
import sys
import winreg
from pathlib import Path

from .config import PROJECT_ROOT

KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
NAME = "Molly"


def command() -> str:
    python = Path(sys.executable).with_name("pythonw.exe")
    return subprocess.list2cmdline([str(python), str(PROJECT_ROOT / "molly" / "launch.pyw"), "--background"])


def is_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as key:
            if winreg.QueryValueEx(key, NAME)[0] != command():
                return False
    except OSError:
        return False
    try:  # Task Manager can switch an entry off without removing it
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED) as key:
            return winreg.QueryValueEx(key, NAME)[0][0] % 2 == 0
    except (OSError, IndexError):
        return True


def set_enabled(on: bool) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, command())
        else:
            _remove(key)
    try:  # forget an earlier "disabled" in Task Manager
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED, 0, winreg.KEY_SET_VALUE) as key:
            _remove(key)
    except OSError:
        pass


def _remove(key) -> None:
    try:
        winreg.DeleteValue(key, NAME)
    except FileNotFoundError:
        pass
