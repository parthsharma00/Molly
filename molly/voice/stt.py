"""Microphone capture and local transcription.

The faster-whisper setup (lazy load, CPU int8, voice activity filter) is adapted
from Synergy's core/speech.py. Its Google fallback is gone: audio never leaves
this computer and is never written to disk. The microphone is open only while
push to talk is held.
"""
from __future__ import annotations

import threading
from typing import Callable

import numpy as np

from ..config import Config, models_dir

SAMPLE_RATE = 16_000
UNSURE = -0.8  # average log probability below which a transcript is flagged for checking


class SpeechError(Exception):
    """A voice problem, explained for the user."""


class Recorder:
    def __init__(self, config: Config, on_level: Callable[[float], None] | None = None):
        self.config, self.on_level = config, on_level
        self.device = ""  # what was actually opened; empty means the Windows default
        self._stream = None
        self._chunks: list[np.ndarray] = []

    def start(self) -> None:
        try:
            from . import audio
            self._chunks, self.device = [], self.config.microphone
            try:
                self._stream = audio.open_input(self.device, SAMPLE_RATE, self._on_audio)
            except LookupError as exc:
                raise SpeechError(f"The microphone you chose ({exc}) isn't connected. Connect it, or pick "
                                  "another in Voice settings.") from exc
        except (ImportError, OSError) as exc:
            raise SpeechError("Microphone support isn't installed. Run setup.cmd again.") from exc
        except SpeechError:
            raise
        except Exception as exc:
            if audio.privacy_blocked():
                raise SpeechError("Windows is blocking microphone access. Turn it on in Settings > Privacy & "
                                  "security > Microphone, including desktop apps.") from exc
            raise SpeechError("I can't open the microphone. Check that it is connected and that no other app "
                              "has exclusive use of it.") from exc

    def _on_audio(self, data, frames, time_info, status) -> None:
        self._chunks.append(data[:, 0].copy())
        if self.on_level:
            self.on_level(float(np.sqrt(np.mean(data ** 2))))

    def stop(self) -> np.ndarray:
        stream, self._stream = self._stream, None
        if stream:
            from . import audio
            audio.close_input(stream)
        chunks, self._chunks = self._chunks, []
        return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)


class Transcriber:
    def __init__(self, config: Config):
        self.config = config
        self._model, self._loaded = None, ""
        self._lock = threading.Lock()

    def load(self) -> None:
        """Load the model. The first use of a new model downloads it once."""
        with self._lock:
            name = self.config.whisper_model
            if self._loaded == name:
                return
            try:
                from faster_whisper import WhisperModel
            except (ImportError, OSError) as exc:
                raise SpeechError("Speech recognition isn't installed. Run setup.cmd again.") from exc
            options = dict(device="cpu", compute_type="int8", download_root=str(models_dir() / "whisper"))
            try:
                try:  # offline first, so starting up never needs a network
                    self._model = WhisperModel(name, local_files_only=True, **options)
                except Exception:
                    self._model = WhisperModel(name, **options)
            except Exception as exc:
                raise SpeechError(f"I couldn't load the speech model '{name}'. Connect to the internet "
                                  "once and run setup.cmd to download it.") from exc
            self._loaded = name

    def segments(self, audio: np.ndarray) -> list:
        """Timed phrases, for cutting a voice recording at a natural pause."""
        self.load()
        return list(self._model.transcribe(audio, language="en", beam_size=5, vad_filter=True)[0])

    def note(self, audio: np.ndarray, check: Callable[[], None]) -> tuple[str, bool]:
        """A recording of someone else, such as a voice note. Returns (text, unsure).

        Unlike push to talk there is no command prompt, which would steer the words. check() may
        raise between phrases, so Stop doesn't wait for a long recording to finish.
        """
        self.load()
        segments, _ = self._model.transcribe(audio, language="en", beam_size=5, vad_filter=True,
                                             condition_on_previous_text=False)
        words, score, length = [], 0.0, 0.0
        for s in segments:
            check()
            words.append(s.text.strip())
            score += s.avg_logprob * (s.end - s.start)
            length += s.end - s.start
        return " ".join(words).strip(), bool(length) and score / length < UNSURE

    def transcribe(self, audio: np.ndarray) -> str:
        self.load()
        segments, _ = self._model.transcribe(
            audio, language="en", beam_size=5, vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500}, condition_on_previous_text=False,
            initial_prompt="Add task finish the report by Friday. Remind me tomorrow. List my tasks. Molly, SUTD, eDimension, MyPortal.")
        return " ".join(s.text.strip() for s in segments).strip()
