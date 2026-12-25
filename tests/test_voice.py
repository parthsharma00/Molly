"""Speech pipeline, custom voice process, microphone diagnosis and overlay logic, without real audio."""
import os
import sys
import threading
import time
from contextlib import contextmanager

import numpy as np
import pytest

from molly.config import Config
from molly.voice import audio, clone, tts

from test_core import FakeModel, Keys, replies, wait  # noqa: F401
from test_core import make  # noqa: F401  (fixture)


class FakeOut:
    latency = 0.01

    def __init__(self, log):
        self.log, self.active = log, True

    def write(self, block):
        self.log.append(len(block))
        time.sleep(0.005)

    def abort(self):
        self.active = False
        self.log.append("abort")

    def stop(self):
        self.active = False


class FakeEngine:
    def __init__(self, seconds=0.5, fail=False):
        self.seconds, self.fail, self.said = seconds, fail, []

    def stream(self, text, cancelled):
        if self.fail:
            raise RuntimeError("broken")
        self.said.append(text)
        yield 1000, np.ones(int(self.seconds * 1000), dtype=np.int16)


@pytest.fixture
def speaker(monkeypatch):
    log = []

    @contextmanager
    def output(rate):
        log.append("open")
        yield FakeOut(log)

    monkeypatch.setattr(audio, "output", output)
    states, captions, errors = [], [], []
    s = tts.Speaker(Config(), states.append, captions.append, on_error=errors.append)
    s._piper, s._sapi = FakeEngine(), FakeEngine()
    s.start()
    s.log, s.states, s.captions, s.errors = log, states, captions, errors
    yield s
    s.close()


def test_sentences_share_one_stream_and_end_once(speaker):
    speaker.say("One."), speaker.say("Two."), speaker.say("Three.")
    assert wait(lambda: speaker.states[-1:] == ["idle"])
    assert speaker.captions == ["One.", "Two.", "Three."]
    assert speaker.states == ["preparing", "playing", "idle"] and speaker.log.count("open") == 1


def test_cancel_cuts_speech_and_drops_the_queue(speaker):
    speaker._piper.seconds = 20
    speaker.say("Long."), speaker.say("Never said.")
    assert wait(lambda: "playing" in speaker.states)
    speaker.cancel()
    assert speaker.states[-1] == "idle"
    assert wait(lambda: speaker.log[-1] == "abort", 0.3)
    speaker._piper.seconds = 0.1
    speaker.say("After.")
    assert wait(lambda: speaker.captions[-1] == "After." and speaker.states[-1] == "idle")
    assert "Never said." not in speaker.captions


def test_broken_voice_falls_back_and_total_failure_is_reported_once(speaker):
    speaker._piper.fail = True
    speaker.say("Hello.")
    assert wait(lambda: speaker._sapi.said == ["Hello."] and speaker.states[-1] == "idle")
    speaker._sapi.fail = True
    speaker.say("A."), speaker.say("B.")
    assert wait(lambda: speaker.states[-1] == "idle" and speaker.errors) and len(speaker.errors) == 1


# Custom voice process, played by a stand-in worker
WORKER = '''
import json, os, struct, sys, time
def send(payload=b"", **h):
    head = json.dumps({**h, "bytes": len(payload)}).encode()
    sys.stdout.buffer.write(struct.pack("<I", len(head)) + head + payload); sys.stdout.buffer.flush()
if sys.argv[1] == "bad": send(event="failed", error="no graphics card"); sys.exit()
send(event="ready", seconds=1.0, gpu_mb=5)
for line in sys.stdin:
    job = json.loads(line)
    if "cancel" in job: continue
    if job["text"] == "die": os._exit(1)
    for _ in range(3): send(b"\\1\\0" * 100, event="audio", id=job["id"], rate=1000)
    send(event="end", id=job["id"])
'''


@pytest.fixture
def custom(monkeypatch, tmp_path):
    monkeypatch.setenv("MOLLY_DATA", str(tmp_path))
    (tmp_path / "worker.py").write_text(WORKER)
    monkeypatch.setattr(clone, "PYTHON", sys.executable)
    monkeypatch.setattr(clone, "WORKER", tmp_path / "worker.py")
    monkeypatch.setattr(clone, "installed_engine", lambda: "good")
    clone.save_voice(np.zeros(100, dtype=np.float32), "hello there", "molly.wav")
    errors = []
    engine = clone.CloneEngine(Config(voice="custom"), errors.append)
    engine.errors = errors
    yield engine
    engine.close()


def never():
    return False


def test_custom_voice_speaks_after_loading_and_close_ends_the_process(custom):
    assert not custom.ready_or_start()  # the ordinary voice is used meanwhile
    assert wait(custom.ready_or_start)
    assert sum(len(sound) for _, sound in custom.stream("hi", never)) == 300
    process = custom._process
    custom.close()
    assert process.poll() is not None and custom.status == "off" and not custom.errors


def test_custom_voice_crash_is_reported_and_left_off(custom):
    custom.start()
    assert wait(custom.ready_or_start)
    with pytest.raises(RuntimeError):
        list(custom.stream("die", never))
    assert wait(lambda: custom.status == "failed" and len(custom.errors) == 1)
    assert not custom.ready_or_start() and custom._process is None


def test_custom_voice_load_failure_gives_the_reason(custom, monkeypatch):
    monkeypatch.setattr(clone, "installed_engine", lambda: "bad")
    custom.start()
    assert wait(lambda: custom.status == "failed") and custom.detail == "no graphics card"


def test_custom_voice_unloads_when_idle(custom):
    custom.config.custom_voice_idle_min = 0
    custom.start()
    assert wait(lambda: custom.status == "ready")
    assert wait(lambda: custom.status == "off") and custom._process is None


def test_reads_stereo_files_at_any_rate(tmp_path):
    import wave
    path = tmp_path / "clip.wav"
    with wave.open(str(path), "wb") as f:
        f.setparams((2, 2, 44_100, 0, "NONE", ""))
        f.writeframes(np.full((44_100, 2), 8000, dtype="<i2").tobytes())
    sound = audio.read_file(str(path), 24_000, 90)
    assert abs(len(sound) - 24_000) < 50 and 0.2 < sound[5000] < 0.4  # mixing stereo changes the level a little
    assert len(audio.read_file(str(path), 24_000, 0.5)) == 12_000


# Microphone
def test_diagnosis(monkeypatch):
    monkeypatch.setattr(audio, "default_input_name", lambda: "Mic")
    monkeypatch.setattr(audio, "privacy_blocked", lambda: False)
    level = [1.0, False]
    monkeypatch.setattr(audio, "_windows_input_level", lambda: tuple(level))
    kind = lambda peak: audio.diagnose(np.array([0, peak], dtype=np.float32)).kind  # noqa: E731
    assert [kind(p) for p in (0.0, 0.0002, 0.01, 0.3)] == ["silent", "silent", "quiet", "ok"]
    why = lambda: audio.diagnose(np.zeros(9)).text  # noqa: E731
    assert "mute key" in why()
    level[1] = True
    assert "muted in Windows" in why()
    monkeypatch.setattr(audio, "privacy_blocked", lambda: True)
    assert "blocking" in why()


def test_other_talk_keys():
    ctrl, alt = 0xA3, 0xA4
    k = Keys(ptt_key="right_ctrl")
    k.step(0, alt), k.step(1, alt), k.step(1)
    assert k.log == []
    k.step(0, ctrl, 0x11), k.step(0.4, ctrl, 0x11), k.step(1, ctrl, 0x11), k.step(1)  # 0x11: generic Ctrl
    assert k.log == ["press", False]


# Silent mode, interrupting, and the overlay
def test_silent_mode_never_speaks(make):
    a = make({"content": "It is Tokyo."})
    a.config.silent = True
    a.submit("What is the capital of Japan?", "voice")
    assert wait(lambda: replies(a)) and a.voice.said == []


def test_interrupt_drops_the_answer_but_accepts_the_next(make):
    def slow(token, on_text):
        while True:
            token.check()
            time.sleep(0.01)
    a = make(slow, {"content": "Second answer."})
    a.submit("Tell me a story")
    time.sleep(0.1)
    a.interrupt()
    assert not a.control.stopped and a.submit("Something else", "command")
    assert wait(lambda: any("Second answer" in r for r in replies(a)))


@pytest.fixture(scope="module")
def qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def pill(qt):
    from molly.ui.overlay import Overlay, OverlayDirector
    config = Config(animations=False)
    overlay = Overlay(config)
    director = OverlayDirector(overlay, config, lambda: False)
    yield director
    overlay.close()


def spin(qt, seconds):
    end = time.time() + seconds
    while time.time() < end:
        qt.processEvents()
        time.sleep(0.005)


def busy(on, **more):
    return "busy", {"busy": on, "overlay": True, "heard": "hi", "cancelled": False, "speaks": True, **more}


def test_overlay_follows_a_spoken_exchange(pill, qt):
    seen = []
    for name, data in [("voice_state", {"state": "listening"}), ("voice_state", {"state": "transcribing"}),
                       ("message", {"role": "user", "source": "voice", "text": "hi"}),
                       ("voice_state", {"state": "idle"}), busy(True), ("reply_delta", {"text": "Hello."}),
                       ("speech", {"state": "preparing"}), ("speech", {"state": "playing", "caption": "Hello."}),
                       busy(False), ("speech", {"state": "idle"})]:
        pill.on_event(name, data)
        seen.append(pill.overlay.state)
    assert seen == ["listening", *["thinking"] * 6, *["speaking"] * 3]
    spin(qt, 0.15)
    assert pill.overlay.state == "done"
    spin(qt, 1.1)
    assert pill.overlay.state == "hidden" and not pill.overlay.isVisible()


def test_overlay_shows_silent_replies_and_hides_cancelled_ones(pill):
    pill.on_event(*busy(True))
    pill.on_event("message", {"role": "assistant", "source": "molly", "text": "Added."})
    pill.on_event(*busy(False, speaks=False))
    assert pill.overlay.state == "reply" and pill.overlay.caption == "Added."
    pill.on_event("voice_state", {"state": "listening"})
    pill.on_event("voice_state", {"state": "idle"})
    assert pill.overlay.state == "hidden"
    pill.on_event(*busy(True))
    pill.on_event(*busy(False, cancelled=True))
    assert pill.overlay.state == "hidden"


def test_overlay_can_be_turned_off(pill):
    pill.config.overlay = "never"
    pill.on_event("voice_state", {"state": "listening"})
    pill.on_event("notice", {"text": "x"})
    assert pill.overlay.state == "hidden"


def test_shortcuts(qt):
    from molly.ui.overlay import GlobalHotkey
    parse = GlobalHotkey._parse
    assert parse("Ctrl+Alt+M") == (3, 0x4D) and parse("Ctrl+Space") == (2, 0x20) and parse("F9") == (0, 0x78)
    assert parse("M") is None and parse("Shift+M") is None  # would break ordinary typing
