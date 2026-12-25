"""Local speech output.

One thread turns sentences into audio and another plays it, so the next sentence is ready
before the current one ends. Everything carries a generation number: cancel() moves it on,
and both threads drop older work, which is how Stop and push to talk cut speech off at once.
"""
from __future__ import annotations

import logging
import queue
import re
import threading
from typing import Callable, Iterator

import numpy as np

from ..config import Config, models_dir
from .clone import CloneEngine

log = logging.getLogger(__name__)
Audio = tuple[int, np.ndarray]  # sample rate, int16 samples
BLOCK_S = 0.05


def speakable(text: str) -> str:
    """Remove markdown that would sound wrong read aloud."""
    text = re.sub(r"```.*?```", " (code shown on screen) ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"^\s*(?:[-*+]|#+|>)\s+", "", text, flags=re.M)
    text = re.sub(r"[*`]|__", "", text)
    text = "".join(c for c in text if ord(c) < 0x2600)  # emoji and symbols
    return re.sub(r"(?<![.!?:,;\s])\s*\n+", ". ", text).strip()


class PiperEngine:
    def __init__(self, config: Config):
        self.config, self._voice, self._name = config, None, ""

    def stream(self, text: str, cancelled: Callable[[], bool]) -> Iterator[Audio]:
        from piper_tts import PiperVoice, SynthesisConfig

        name = self.config.fallback_voice if self.config.voice in ("custom", "sapi") else self.config.voice
        if self._name != name:
            self._voice = PiperVoice.load(models_dir() / "piper" / f"{name}.onnx")
            self._name = name
        settings = SynthesisConfig(length_scale=1 / min(max(self.config.speech_rate, 0.5), 2))
        for chunk in self._voice.synthesize(text, settings):
            yield self._voice.config.sample_rate, chunk.audio_int16_array


class SapiEngine:
    """The voice built into Windows. Always there, so it is the last resort."""

    def __init__(self, config: Config):
        self.config = config

    def stream(self, text: str, cancelled: Callable[[], bool]) -> Iterator[Audio]:
        import comtypes
        import comtypes.client

        comtypes.CoInitialize()
        voice = comtypes.client.CreateObject("SAPI.SpVoice")
        memory = comtypes.client.CreateObject("SAPI.SpMemoryStream")
        memory.Format.Type = 22  # 22 kHz, 16-bit, mono
        voice.AudioOutputStream = memory
        voice.Rate = round((min(max(self.config.speech_rate, 0.5), 2) - 1) * 8)
        voice.Speak(text)
        yield 22_050, np.frombuffer(bytes(bytearray(memory.GetData())), dtype=np.int16)


class Speaker:
    """on_state(state): idle | preparing | playing. on_level(level, delay) follows real playback."""

    def __init__(self, config: Config, on_state: Callable[[str], None] = lambda state: None,
                 on_caption: Callable[[str], None] = lambda text: None,
                 on_level: Callable[[float, float], None] = lambda level, delay: None,
                 on_error: Callable[[str], None] = lambda message: None):
        self.config = config
        self.on_state, self.on_caption, self.on_level, self.on_error = on_state, on_caption, on_level, on_error
        self.clone = CloneEngine(config, on_error)
        self._piper, self._sapi = PiperEngine(config), SapiEngine(config)
        self._text: queue.Queue = queue.Queue()
        self._audio: queue.Queue = queue.Queue(maxsize=40)
        self._lock = threading.RLock()
        self._generation = self._pending = 0
        self._state, self._failed, self._closed = "idle", False, False
        self._new_reply = self._use_clone = False
        self._threads = [threading.Thread(target=t, name=n, daemon=True)
                         for t, n in ((self._synthesise, "speech-make"), (self._play, "speech-play"))]

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def say(self, text: str) -> None:
        if text := speakable(text):
            with self._lock:
                self._pending += 1
                self._text.put((self._generation, text))
                if self._state == "idle":
                    self._new_reply = True
                    self._set("preparing")

    def play(self, sound: np.ndarray, rate: int) -> None:
        """Play a recording, for the microphone test. Handled like speech, so Stop cuts it off."""
        with self._lock:
            self._pending += 1
            generation = self._generation

        def hand_over() -> None:
            self._hand_over(generation, "", (rate, sound))
            self._hand_over(generation, "", None)
        threading.Thread(target=hand_over, daemon=True).start()

    def warm_up(self) -> None:
        """Speech is likely soon, so start loading the custom voice if it is in use."""
        if self.config.voice == "custom" and self.config.speak != "off" and not self.config.silent:
            self.clone.ready_or_start()

    def cancel(self) -> None:
        """Stop talking now and forget anything queued."""
        with self._lock:
            self._generation += 1
            self._pending = 0
            self._set("idle")

    def close(self) -> None:
        self.cancel()
        self._closed = True
        self._text.put(None)
        self.clone.close()

    def _set(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.on_state(state)

    def _stale(self, generation: int) -> bool:
        return self._closed or generation != self._generation

    # Text to audio
    def _synthesise(self) -> None:
        while (item := self._text.get()) is not None:
            generation, text = item
            if self._stale(generation):
                continue
            self._make(generation, text)
            self._hand_over(generation, text, None)

    def _engines(self) -> list:
        if self._new_reply:  # decided once per reply, so the voice never changes partway through
            self._new_reply = False
            self._use_clone = self.config.voice == "custom" and self.clone.ready_or_start()
        if self._use_clone and self.clone.status == "ready":
            return [self.clone, self._piper, self._sapi]
        return [self._sapi] if self.config.voice == "sapi" else [self._piper, self._sapi]

    def _make(self, generation: int, text: str) -> None:
        for engine in self._engines():
            started = False
            try:
                for audio in engine.stream(text, lambda: self._stale(generation)):
                    if self._stale(generation):
                        return
                    started = True
                    self._hand_over(generation, text, audio)
                self._failed = False
                return
            except Exception as exc:
                if self._stale(generation):
                    return
                log.warning("%s failed: %s", type(engine).__name__, exc)
                if started:  # don't repeat half a sentence in another voice
                    return
        self._report_failure()

    def _report_failure(self) -> None:
        if not self._failed:  # say so once, not for every sentence
            self._failed = True
            self.on_error("I can't speak right now. Check the speaker output, or run setup.cmd again.")

    def _hand_over(self, generation: int, text: str, audio: Audio | None) -> None:
        while not self._stale(generation):
            try:
                self._audio.put((generation, text, audio), timeout=0.1)
                return
            except queue.Full:
                pass

    # Audio to speaker
    def _play(self) -> None:
        while not self._closed:
            try:
                item = self._audio.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                while item:  # one output stream for as long as sentences follow each other
                    item = self._play_run(item)
            except Exception as exc:
                log.warning("Playback failed: %s", exc)
                self._report_failure()
                self.cancel()

    def _play_run(self, item: tuple) -> tuple | None:
        """Play from `item` until speech ends, is cancelled, or needs another sample rate."""
        from . import audio

        generation, text, sound = item
        if self._stale(generation) or sound is None:
            self._finished(generation)
            return None
        rate, block, caption = sound[0], int(sound[0] * BLOCK_S), None
        with audio.output(rate) as out:
            while True:
                if self._stale(generation):
                    out.abort()
                    return None
                if sound is None:
                    if self._finished(generation, out):
                        return None
                elif sound[0] != rate:
                    return generation, text, sound
                else:
                    if caption != text:
                        caption = text
                        with self._lock:
                            if self._stale(generation):
                                continue
                            self._set("playing")
                            self.on_caption(text)
                    for start in range(0, len(sound[1]), block):
                        piece = sound[1][start:start + block]
                        if self._stale(generation):
                            break
                        self.on_level(float(np.sqrt(np.mean((piece / 32768.0) ** 2))), out.latency)
                        out.write(piece.astype(np.int16).reshape(-1, 1))
                    if self._stale(generation):
                        continue
                while True:
                    try:
                        generation_, text, sound = self._audio.get(timeout=0.05)
                    except queue.Empty:
                        if self._stale(generation):
                            break
                        continue
                    if generation_ == generation:
                        break
                    if not self._stale(generation_):
                        out.abort()
                        return generation_, text, sound

    def _finished(self, generation: int, out=None) -> bool:
        """Count a sentence as done. True when it was the last one."""
        with self._lock:
            if self._stale(generation):
                return True
            self._pending -= 1
            if self._pending:
                return False
        if out:
            out.stop()  # let the last words be heard before saying we are finished
        with self._lock:
            if not self._stale(generation) and not self._pending:
                self._set("idle")
        return True  # anything added meanwhile starts a new stream
