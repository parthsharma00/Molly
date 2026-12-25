"""The custom voice: a reference recording, and the process that speaks in its voice.

The recording stays in data/voice on this computer. While the model loads, or if it fails,
the engine reports "not ready" and the speech pipeline uses the ordinary voice instead.
"""
from __future__ import annotations

import json
import logging
import queue
import shutil
import struct
import subprocess
import threading
import time
import wave
from datetime import date
from pathlib import Path
from typing import Callable, Iterator

import numpy as np

from ..config import PROJECT_ROOT, Config, data_dir
from .audio import read_file

log = logging.getLogger(__name__)
PYTHON = PROJECT_ROOT / ".venv-voice" / "Scripts" / "python.exe"
WORKER = Path(__file__).with_name("clone_worker.py")
REFERENCE_RATE = 24_000
MIN_S, MAX_S = 4.0, 14.0
LOAD_LIMIT_S, REPLY_LIMIT_S, RETRY_S = 120, 20, 600


def installed_engine() -> str:
    """Written by setup-voice.cmd: "qwen", "chatterbox", or empty."""
    marker = PYTHON.parent.parent / "molly-engine.txt"
    return marker.read_text().strip() if marker.exists() and PYTHON.exists() else ""


# The reference recording
class RecordingError(Exception):
    """The recording can't be used. The message says why."""


def voice_dir() -> Path:
    return data_dir() / "voice"


def saved_voice() -> dict | None:
    folder = voice_dir()
    try:
        info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
        info["text"] = (folder / "reference.txt").read_text(encoding="utf-8")
        return info if (folder / "reference.wav").exists() else None
    except (OSError, ValueError):
        return None


def prepare_reference(path: str, transcriber) -> tuple[np.ndarray, str]:
    """Read any common audio file, keep one clean stretch of speech, and write down its words."""
    try:
        audio = read_file(path, REFERENCE_RATE, 90)
    except Exception as exc:
        log.warning("Could not read %s: %s", path, exc)
        raise RecordingError("That file couldn't be read as audio. Try a WAV, MP3 or M4A recording.") from exc
    if len(audio) < MIN_S * REFERENCE_RATE:
        raise RecordingError(f"That recording is too short. Use at least {MIN_S:.0f} seconds of clear speech; "
                              "10 to 15 is ideal.")
    peak = float(np.abs(audio).max())
    if peak < 0.01:
        raise RecordingError("That recording is almost silent.")
    segments = transcriber.segments(read_file(path, 16_000, 90))
    if not segments:
        raise RecordingError("No speech was found in that recording.")
    start, end, words = segments[0].start, segments[0].end, [segments[0].text.strip()]
    for s in segments[1:]:
        if s.end - start > MAX_S:
            break
        end, words = s.end, [*words, s.text.strip()]
    end = min(end, start + MAX_S + 4)
    if end - start < MIN_S - 1:
        raise RecordingError("There isn't enough clear speech near the start. Use a recording of one person "
                              "talking for about 10 seconds, without music or background noise.")
    clip = audio[max(0, int((start - 0.1) * REFERENCE_RATE)):int((end + 0.15) * REFERENCE_RATE)]
    return clip * (0.9 / float(np.abs(clip).max())), " ".join(words)


def save_voice(clip: np.ndarray, text: str, source: str) -> None:
    folder = voice_dir()
    folder.mkdir(exist_ok=True)
    with wave.open(str(folder / "reference.wav"), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(REFERENCE_RATE)
        f.writeframes((np.clip(clip, -1, 1) * 32767).astype("<i2").tobytes())
    (folder / "reference.txt").write_text(text.strip(), encoding="utf-8")
    (folder / "info.json").write_text(json.dumps(
        {"source": source, "added": date.today().isoformat(), "permission_confirmed": True}), encoding="utf-8")


def save_transcript(text: str) -> None:
    (voice_dir() / "reference.txt").write_text(text.strip(), encoding="utf-8")


def remove_voice() -> None:
    shutil.rmtree(voice_dir(), ignore_errors=True)


# The model process
class CloneEngine:
    """status: off | loading | ready | failed."""

    def __init__(self, config: Config, on_error: Callable[[str], None] = lambda message: None):
        self.config, self.on_error = config, on_error
        self.status, self.detail = "off", ""
        self.load_seconds = 0.0
        self._process: subprocess.Popen | None = None
        self._events: queue.Queue = queue.Queue()
        self._lock = threading.RLock()
        self._next_id, self._last_used = 0, 0.0

    def problem(self) -> str:
        """Why the custom voice can't be used at all, or empty."""
        if not installed_engine():
            return "The voice model isn't installed. Run setup-voice.cmd in the Molly folder."
        if not saved_voice():
            return "Choose a recording first."
        return ""

    def ready_or_start(self) -> bool:
        """True when it can speak now. Otherwise starts loading, for next time."""
        if self.status == "ready" and self._process and self._process.poll() is None:
            return True
        failed_long_ago = self.status == "failed" and time.monotonic() - self._last_used > RETRY_S
        if self.status in ("off", "ready") or failed_long_ago:  # "ready" here means the process died
            self.start()
        return False

    def start(self) -> None:
        with self._lock:
            if self.status == "loading":
                return
            self._stop_process()
            if problem := self.problem():
                self.status, self.detail = "failed", problem
                return
            self.status, self.detail = "loading", ""
            logs = data_dir() / "logs"
            logs.mkdir(exist_ok=True)
            folder = voice_dir()
            with open(logs / "custom-voice.log", "w", encoding="utf-8") as errors:
                self._process = subprocess.Popen(
                    [str(PYTHON), "-I", str(WORKER), installed_engine(),
                     str(folder / "reference.wav"), str(folder / "reference.txt")],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                    creationflags=subprocess.CREATE_NO_WINDOW)
            self._events = queue.Queue()
            self._last_used = time.monotonic()
            process, events = self._process, self._events
        threading.Thread(target=self._read, args=(process, events), name="custom-voice", daemon=True).start()
        threading.Thread(target=self._watch, args=(process,), name="custom-voice-idle", daemon=True).start()

    def _read(self, process: subprocess.Popen, events: queue.Queue) -> None:
        try:
            while head := process.stdout.read(4):
                header = json.loads(process.stdout.read(struct.unpack("<I", head)[0]))
                payload = process.stdout.read(header["bytes"])
                if header["event"] == "ready":
                    with self._lock:
                        if process is self._process:
                            self.status, self.load_seconds = "ready", header["seconds"]
                            self._last_used = time.monotonic()
                    log.info("Custom voice ready in %s s, using %s MB", header["seconds"], header["gpu_mb"])
                elif header["event"] == "failed":
                    self._fail(process, header["error"])
                else:
                    events.put((header, payload))
        except (OSError, ValueError, struct.error) as exc:
            log.info("Custom voice channel closed: %s", exc)
        events.put(({"event": "gone"}, b""))
        self._fail(process, "it closed unexpectedly")

    def _watch(self, process: subprocess.Popen) -> None:
        """Give up on a stuck load, and free the GPU once the voice has been idle for a while."""
        while process is self._process and process.poll() is None:
            time.sleep(1)
            waited = time.monotonic() - self._last_used
            if self.status == "loading" and waited > LOAD_LIMIT_S:
                self._fail(process, "loading took too long")
            elif self.status == "ready" and waited > self.config.custom_voice_idle_min * 60:
                log.info("Custom voice unloaded after being idle")
                self.close()

    def _fail(self, process: subprocess.Popen, reason: str) -> None:
        with self._lock:
            if process is not self._process:  # closed on purpose, or already replaced
                return
            self.status, self.detail = "failed", reason
            self._stop_process()
        log.warning("Custom voice failed: %s", reason)
        self.on_error(f"The custom voice stopped working ({reason}). I'm using the ordinary voice. "
                      "Details are in data\\logs\\custom-voice.log.")

    def _stop_process(self) -> None:
        process, self._process = self._process, None
        if process and process.poll() is None:
            process.kill()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                log.warning("The custom voice process did not end")

    def close(self) -> None:
        """End the process, which frees its GPU memory. It starts again when next needed."""
        with self._lock:
            self._stop_process()
            self.status, self.detail = "off", ""

    def _send(self, message: dict) -> None:
        with self._lock:
            if not self._process:
                raise RuntimeError("the custom voice is not running")
            self._process.stdin.write(json.dumps(message).encode() + b"\n")
            self._process.stdin.flush()

    def stream(self, text: str, cancelled: Callable[[], bool]) -> Iterator[tuple[int, np.ndarray]]:
        self._next_id += 1
        id, events, heard = self._next_id, self._events, time.monotonic()
        self._last_used = heard
        self._send({"id": id, "text": text})
        while True:
            if cancelled():
                self._send({"cancel": id})
                return
            try:
                header, payload = events.get(timeout=0.05)
            except queue.Empty:
                if time.monotonic() - heard > REPLY_LIMIT_S:
                    self._fail(self._process, "it stopped responding")
                    raise RuntimeError("no audio from the custom voice") from None
                continue
            if header["event"] == "gone":
                raise RuntimeError("the custom voice process ended")
            if header.get("id") != id:  # left over from something cancelled
                continue
            heard = self._last_used = time.monotonic()
            if header["event"] == "error":
                raise RuntimeError(header["error"])
            if header["event"] == "end":
                return
            yield header["rate"], np.frombuffer(payload, dtype="<i2")
