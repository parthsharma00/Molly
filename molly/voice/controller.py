"""Push to talk, end to end: hold, record, release, transcribe, submit."""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

import numpy as np

from ..assistant import Assistant
from ..config import Config
from .audio import MicReport, boost, diagnose, measure, worth_recognising
from .hotkey import PushToTalk, talk_key
from .stt import SAMPLE_RATE, Recorder, SpeechError, Transcriber
from .tts import Speaker

log = logging.getLogger(__name__)
MIN_SECONDS = 0.4


def hear(transcriber: Transcriber, recorder: Recorder, audio: np.ndarray) -> tuple[str, MicReport]:
    """(words, verdict) for a recording. Only an "ok" verdict may be acted on."""
    if recorder.lost:
        return "", MicReport("unavailable", f"{recorder.device or 'The microphone'} stopped sending while you were "
                                            "speaking. Check that it is still connected, then try again.")
    sound = measure(audio)
    log.info("Microphone %s (%s): speech %.0f dB, background %.0f dB, peak %.0f dB",
             recorder.device, recorder.mode, sound.speech, sound.floor, sound.peak)
    text, unsure = transcriber.listen(boost(audio)) if worth_recognising(sound) else ("", False)
    return text, diagnose(audio, recorder.device, text, unsure, recorder.mode)


class VoiceController:
    """Emits: voice_state (idle | listening | transcribing), level, notice.

    While `on_test` is set (the microphone test in Voice settings), recordings go there
    as (audio, text, verdict) and are never treated as commands.
    """

    def __init__(self, assistant: Assistant, config: Config, speaker: Speaker,
                 emit: Callable[[str, dict[str, Any]], None]):
        self.assistant, self.config, self.speaker, self.emit = assistant, config, speaker, emit
        self.recorder = Recorder(config, lambda level: emit("level", {"level": level}))
        self.transcriber = Transcriber(config)
        self.hotkey = PushToTalk(config, self.press, self.release)
        self._lock = threading.RLock()
        self._recording = False
        self._token = None
        self.on_test: Callable[[np.ndarray, str, MicReport], None] | None = None
        self._noted = ""

    def start(self) -> None:
        self.assistant.control.subscribe(lambda stopped: self.release(True) if stopped else None)
        self.hotkey.start()
        threading.Thread(target=self._preload, name="speech-load", daemon=True).start()

    def close(self) -> None:
        self.hotkey.close()
        self.release(True)

    def _preload(self) -> None:
        try:
            import sounddevice  # noqa: F401  slow to import, so do it before the first press
        except (ImportError, OSError) as exc:
            log.warning("Audio is unavailable: %s", exc)
        try:
            self.transcriber.load()
        except SpeechError as exc:
            log.warning("%s", exc)
            self.emit("notice", {"text": str(exc)})

    def press(self) -> None:
        with self._lock:
            if self._recording:
                return
            self.speaker.cancel()  # never record Molly's own voice
            if self.assistant.control.stopped and not self.on_test:
                self.emit("notice", {"text": "Molly is paused. Press Resume first."})
                return
            self._token = self.assistant.control.token()
            try:
                self.recorder.start()
            except SpeechError as exc:
                self.emit("notice", {"text": str(exc)})
                return
            self._recording = True
        log.info("Listening")
        if self.recorder.note != self._noted:  # say once that another microphone is in use
            self._noted = self.recorder.note
            if self._noted:
                self.emit("notice", {"text": self._noted})
        self.speaker.warm_up()
        self.emit("voice_state", {"state": "listening"})

    def release(self, cancelled: bool = False) -> None:
        with self._lock:
            if not self._recording:
                return
            self._recording = False
            audio, token = self.recorder.stop(), self._token
        log.info("Recorded %.1f s%s", len(audio) / SAMPLE_RATE, ", cancelled by Stop or another key" if cancelled else "")
        if cancelled:
            self.emit("voice_state", {"state": "idle"})
        elif len(audio) < MIN_SECONDS * SAMPLE_RATE:
            self.emit("voice_state", {"state": "idle"})
            self.emit("notice", {"text": "That was too short to hear. Hold " + talk_key(self.config)[0] + " while you speak."})
        else:
            self.emit("voice_state", {"state": "transcribing"})
            threading.Thread(target=self._transcribe, args=(audio, token), daemon=True).start()

    def _transcribe(self, audio: np.ndarray, token) -> None:
        notice = None
        try:
            text, report = hear(self.transcriber, self.recorder, audio)
            if self.on_test:
                self.on_test(audio, text, report)
                return
            if token.cancelled:
                return
            if report.kind == "ok":
                self.assistant.submit(text, "voice")
            else:
                notice = report.text
        except SpeechError as exc:
            notice = str(exc)
        except Exception as exc:
            log.exception("Transcription failed")
            notice = f"Speech recognition failed: {exc}"
        finally:
            with self._lock:
                if not self._recording:
                    self.emit("voice_state", {"state": "idle"})
        if notice:
            self.emit("notice", {"text": notice})
