"""Updates. This computer gets them from Molly's GitHub repository, and hands phone updates to the paired phone.

Nothing is installed until the user presses the button. Git checks that a download is complete, only
moves forward along the published history, and never overwrites changed files.

To offer the phone a new build:  python -m molly.update --phone android/app/build/outputs/apk/release
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT

log = logging.getLogger(__name__)
PIECE = 3 * 512 * 1024  # a multiple of 3, so the encoded pieces have no padding


class UpdateProblem(Exception):
    """Why an update can't be found or installed, explained for the user."""


@dataclass
class Update:
    commit: str
    changes: list[str]


class Updater:
    def __init__(self, root: Path = PROJECT_ROOT, branch: str = "main"):
        self.root, self.branch = root, branch

    def _git(self, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                                  env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"})
        except FileNotFoundError as exc:
            raise UpdateProblem("Updates need Git, which isn't installed on this computer.") from exc
        except subprocess.TimeoutExpired as exc:
            raise UpdateProblem("GitHub took too long to answer. Try again later.") from exc

    def _read(self, *args: str) -> str:
        done = self._git(*args)
        if done.returncode:
            log.warning("git %s: %s", args[0], done.stderr.strip())
            raise UpdateProblem("This copy of Molly can't be updated from here, because it isn't a Git copy of the project.")
        return done.stdout.strip()

    def check(self) -> Update | None:
        """What is new, or None. Downloads the changes but installs nothing."""
        here = self._read("rev-parse", "HEAD")
        fetched = self._git("fetch", "--quiet", "--no-tags", "origin", self.branch, timeout=180)
        if fetched.returncode:
            log.warning("Update check failed: %s", fetched.stderr.strip())
            raise UpdateProblem("Molly couldn't reach GitHub to look for updates. Check your internet connection.")
        there = self._read("rev-parse", "FETCH_HEAD")
        if self._git("diff", "--quiet", here, there).returncode == 0 or self._git("merge-base", "--is-ancestor", there, here).returncode == 0:
            return None
        if self._git("merge-base", "--is-ancestor", here, there).returncode:
            raise UpdateProblem("This copy of Molly has changes of its own, so it can't be updated automatically.")
        subjects = self._read("log", "--no-merges", "--format=%s", "-n", "15", f"{here}..{there}").splitlines()
        return Update(there, subjects or ["Small fixes"])

    def install(self, update: Update) -> None:
        """Move to the new version and make sure it can start. Puts the old one back if it can't."""
        if self._read("status", "--porcelain", "--untracked-files=no"):
            raise UpdateProblem("Some of Molly's own files were changed on this computer, so nothing was updated.")
        before = self._read("rev-parse", "HEAD")
        needs = self._git("diff", "--quiet", before, update.commit, "--", "requirements.txt").returncode != 0
        if self._git("merge", "--ff-only", "--quiet", update.commit).returncode:
            raise UpdateProblem("The update couldn't be put in place. Nothing was changed.")
        python = Path(sys.executable).with_name("python.exe")
        steps = [([str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", "requirements.txt"], 900)] if needs else []
        steps.append(([str(python), "-c", "import molly.ui.app"], 120))
        for command, limit in steps:
            try:
                done = subprocess.run(command, cwd=self.root, capture_output=True, text=True, errors="replace", timeout=limit,
                                      creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
                problem = done.stderr.strip() if done.returncode else ""
            except (OSError, subprocess.TimeoutExpired) as exc:
                problem = str(exc) or "failed"
            if problem:
                log.error("Update failed, going back to %s: %s", before[:8], problem[-2000:])
                self._git("reset", "--quiet", "--keep", before)
                raise UpdateProblem("The new version couldn't start on this computer, so Molly kept the one you have. The log has the details.")
        log.info("Updated from %s to %s", before[:8], update.commit[:8])


def restart_command() -> list[str]:
    """Start Molly again once this process has ended."""
    return [str(Path(sys.executable).with_name("pythonw.exe")), str(PROJECT_ROOT / "molly" / "launch.pyw"), "--after", str(os.getpid())]


# The phone's app
def phone_folder() -> Path:
    return Path(os.environ.get("MOLLY_UPDATES") or PROJECT_ROOT / "updates")


class PhoneUpdate:
    """The newest phone app on this computer. The paired phone fetches it over its own encrypted connection."""

    def __init__(self, folder: Path | None = None):
        self.folder = folder or phone_folder()

    def about(self) -> dict[str, Any] | None:
        try:
            about = json.loads((self.folder / "molly-phone.json").read_text(encoding="utf-8"))
            if (self.folder / "molly-phone.apk").stat().st_size == about["size"]:
                return {k: about[k] for k in ("code", "version", "size", "sha256")}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def piece(self, offset: int) -> str:
        with open(self.folder / "molly-phone.apk", "rb") as file:
            file.seek(max(0, offset))
            return base64.b64encode(file.read(PIECE)).decode()

    def offer(self, build: Path) -> dict[str, Any]:
        """Put a finished Android build where the phone can fetch it."""
        built = json.loads((build / "output-metadata.json").read_text(encoding="utf-8"))
        part = next(e for e in built["elements"] if any(f["value"] == "arm64-v8a" for f in e["filters"]))
        self.folder.mkdir(parents=True, exist_ok=True)
        new = self.folder / "molly-phone.new"
        shutil.copyfile(build / part["outputFile"], new)
        with open(new, "rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        about = {"code": part["versionCode"], "version": part["versionName"], "size": new.stat().st_size, "sha256": digest}
        (self.folder / "molly-phone.json").unlink(missing_ok=True)  # so the old description never goes with the new file
        new.replace(self.folder / "molly-phone.apk")
        (self.folder / "molly-phone.json").write_text(json.dumps(about, indent=2), encoding="utf-8")
        return about


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--phone":
        sys.exit("Usage: python -m molly.update --phone <folder with the release build>")
    offered = PhoneUpdate().offer(Path(sys.argv[2]))
    print(f"The phone will be offered version {offered['version']} (build {offered['code']}).")
