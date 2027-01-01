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
import time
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

    def piece(self, sha256: str, offset: int) -> str | None:
        """Part of that exact build, or None if it isn't the one on offer. Never part of another build."""
        about = self.about()
        if not about or about["sha256"] != sha256:
            return None
        if not 0 <= offset < about["size"]:
            raise ValueError(f"the phone app has no byte {offset}")
        try:
            with open(self.folder / "molly-phone.apk", "rb") as file:
                file.seek(offset)
                data = file.read(PIECE)
        except OSError:  # it is being replaced right now
            return None
        return base64.b64encode(data).decode() if self.about() == about else None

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
        if old := self.about():
            problem = ""
            if about["code"] < old["code"]:
                problem = f"The phone is already offered build {old['code']}, which is newer than build {about['code']}. Nothing was changed."
            elif about["code"] == old["code"] and digest != old["sha256"]:
                problem = f"The phone is already offered a different build {old['code']}. Commit your changes, so the number goes up, and build again."
            if problem:
                new.unlink()
                raise UpdateProblem(problem)
        described = self.folder / "molly-phone.json"
        described.unlink(missing_ok=True)  # so the old description never goes with the new file
        for left in range(50, -1, -1):  # Windows won't replace a file while the phone is reading a piece of it
            try:
                new.replace(self.folder / "molly-phone.apk")
                break
            except PermissionError as exc:
                if not left:
                    if old:
                        described.write_text(json.dumps(old, indent=2), encoding="utf-8")
                    raise UpdateProblem("The phone app is in use, so it couldn't be replaced. Try again in a minute.") from exc
                time.sleep(0.1)
        described.write_text(json.dumps(about, indent=2), encoding="utf-8")
        return about


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--phone":
        sys.exit("Usage: python -m molly.update --phone <folder with the release build>")
    try:
        offered = PhoneUpdate().offer(Path(sys.argv[2]))
    except UpdateProblem as exc:
        sys.exit(str(exc))
    print(f"The phone will be offered version {offered['version']} (build {offered['code']}).")
