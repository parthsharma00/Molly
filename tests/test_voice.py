"""Speech pipeline, custom voice process, microphone diagnosis and overlay logic, without real audio."""
import os
import sys
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import pytest

from molly.config import Config
from molly.voice import audio, clone, tts
from molly.voice.controller import hear
from molly.voice.hotkey import FIND_S, KeyFinder, key_name, talk_key
from molly.voice.stt import Recorder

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
    kind = lambda peak: audio.diagnose(np.full(8000, peak, dtype=np.float32)).kind  # noqa: E731
    assert [kind(p) for p in (0.0, 0.00005, 0.002, 0.3)] == ["silent", "silent", "quiet", "ok"]
    why = lambda **more: audio.diagnose(np.zeros(8000), **more).text  # noqa: E731
    assert "sent only silence" in why() and "mute key" not in why() and "noise suppression" not in why()
    assert "noise suppression" in why(mode="processed")
    level[1] = True
    assert "muted in Windows" in why()
    monkeypatch.setattr(audio, "privacy_blocked", lambda: True)
    assert audio.diagnose(np.zeros(8000)).kind == "unavailable" and "blocking" in why()


# Synthetic recordings: "speech" is bursts of noise (syllables) over a steady background
def recording(speech_db, background_db=-75.0, seconds=2.0, seed=0):
    rng = np.random.default_rng(seed)
    n = int(seconds * 16_000)
    sound = rng.normal(0, 10 ** (background_db / 20), n)
    if speech_db is not None:
        syllables = np.sin(2 * np.pi * 3 * np.arange(n) / 16_000) > 0
        sound += syllables * rng.normal(0, 10 ** (speech_db / 20), n)
    return sound.astype(np.float32)


class Ears:
    """A stand-in for Whisper that remembers what it was given."""

    def __init__(self, text="", unsure=False):
        self.text, self.unsure, self.given = text, unsure, []

    def listen(self, sound):
        self.given.append(audio.measure(sound).speech)
        return self.text, self.unsure


def judge(sound, ears, lost=False):
    recorder = Recorder(Config())
    recorder.device, recorder.lost = "Mic", lost
    return hear(ears, recorder, sound)


@pytest.fixture
def mic(monkeypatch):
    monkeypatch.setattr(audio, "default_input_name", lambda: "Mic")
    monkeypatch.setattr(audio, "privacy_blocked", lambda: False)
    monkeypatch.setattr(audio, "_windows_input_level", lambda: (1.0, False))


def test_the_four_outcomes_are_told_apart_by_measurement(mic):
    assert judge(recording(-30), Ears("stop"), lost=True)[1].kind == "unavailable"
    silent = Ears("invented")
    assert judge(np.zeros(32_000, dtype=np.float32), silent)[1].kind == "silent" and not silent.given
    _, quiet = judge(recording(-60), Ears())
    assert quiet.kind == "quiet" and "-60 dB" in quiet.text and "-45 dB" in quiet.text
    assert judge(recording(-30), Ears())[1].kind == "unclear"
    doubtful = judge(recording(-30), Ears("delete it", unsure=True))[1]
    assert doubtful.kind == "unclear" and "delete it" in doubtful.text and "didn't act" in doubtful.text
    assert judge(recording(-30), Ears("stop"))[1].kind == "ok"


def test_quiet_speech_is_raised_before_recognition(mic):
    ears = Ears("stop")
    assert judge(recording(-60, -80), ears)[1].kind == "ok"
    assert abs(ears.given[0] - audio.TARGET_DB) < 1
    loud = recording(-30)
    assert audio.boost(loud) is loud
    assert np.abs(audio.boost(recording(-60, -80))).max() <= 1
    assert judge(recording(-60, -80), Ears("delete it", unsure=True))[1].kind == "quiet"


@pytest.mark.parametrize("noise", [-70, -60, -50])
def test_faint_noise_never_becomes_words(mic, noise):
    ears = Ears("add task")
    text, report = judge(recording(None, noise), ears)
    assert (text, report.kind, ears.given) == ("", "quiet", [])
    assert "background noise" in report.text


def test_the_display_and_the_checks_measure_the_same_thing():
    levels, sound = [], recording(None, -52)
    recorder = Recorder(Config(), levels.append)
    for i in range(0, len(sound), 160):  # 10 ms blocks, as a device delivers them
        recorder._on_audio(sound[i:i + 160, None], 160, None, None)
    assert abs(float(audio.decibels(levels[-1])) - audio.measure(sound).speech) < 1
    assert [audio.meter(db) for db in (-200, audio.METER_DB, 0, 3)] == [0, 0, 1, 1]
    assert audio.meter(audio.LOUD_DB) == pytest.approx(1 - audio.LOUD_DB / audio.METER_DB)


# Devices, played by a stand-in for sounddevice
class FakeSound:
    def __init__(self, *names):
        self.plugged, self.default, self.opened, self.fail = list(names), 0, [], set()

    def WasapiSettings(self, **_):
        return SimpleNamespace(_streaminfo=SimpleNamespace(streamOption=0, streamCategory=0))

    def _terminate(self):
        pass

    _initialize = _terminate

    def query_hostapis(self):
        return [{"name": "MME", "default_input_device": 0},
                {"name": "Windows WASAPI", "default_input_device": 1 + self.default if self.plugged else -1}]

    def query_devices(self, index=None):
        found = [{"name": "Microsoft Sound Mapper - Input", "hostapi": 0, "max_input_channels": 2}] if self.plugged else []
        found += [{"name": n, "hostapi": 1, "max_input_channels": 2} for n in self.plugged]
        return found if index is None else found[index]

    def InputStream(self, device, extra_settings, **_):
        mode = None if extra_settings is None else (extra_settings._streaminfo.streamOption,
                                                    extra_settings._streaminfo.streamCategory)
        if mode in self.fail:
            raise OSError("unsupported")
        self.opened.append((self.query_devices(device)["name"], mode))
        return SimpleNamespace(start=lambda: None, stop=lambda: None, close=lambda: None)


@pytest.fixture
def devices(monkeypatch):
    fake = FakeSound("Array (AMD)", "Headset (USB)")
    monkeypatch.setattr(audio, "_sd", lambda: fake)
    monkeypatch.setattr(audio, "_open_streams", 0)
    return fake


def opened(chosen=""):
    result = audio.open_input(chosen, 16_000, None)
    audio.close_input(result.stream)
    return result


def test_devices_are_listed_once(devices):
    devices.plugged += ["Headset (USB)", "Headset (2- USB)"]
    assert audio.inputs() == ["Array (AMD)", "Headset (2- USB)"]


def test_follows_the_default_and_recovers_an_unplugged_choice(devices):
    assert (opened().device, opened().mode) == ("Array (AMD)", "raw")
    devices.default = 1
    assert opened().device == "Headset (USB)"
    devices.default = 0
    assert opened("Headset (USB)").note == ""
    devices.plugged.remove("Headset (USB)")
    away = opened("Headset (USB)")
    assert away.device == "Array (AMD)" and "isn't connected, so I'm using Array (AMD)" in away.note
    devices.plugged.append("Headset (2- USB)")  # back, in another port
    back = opened("Headset (USB)")
    assert (back.device, back.note) == ("Headset (2- USB)", "")
    devices.plugged.clear()
    with pytest.raises(LookupError):
        opened()


def test_falls_back_when_the_unprocessed_signal_is_refused(devices):
    devices.fail = {(1, 0)}
    assert opened().mode == "speech"
    devices.fail = {(1, 0), (0, 9), (0, 0)}
    assert opened().mode == "processed" and devices.opened[-1] == ("Microsoft Sound Mapper - Input", None)


def test_a_microphone_that_stops_sending_is_noticed(devices):
    now = [0.0]
    recorder = Recorder(Config(), clock=lambda: now[0])
    recorder.start()
    recorder._on_audio(np.zeros((8000, 1), dtype=np.float32), 8000, None, None)
    now[0] = 3.0
    recorder.stop()
    assert recorder.lost


def test_the_microphone_check_prints_numbers_and_names_only(devices, monkeypatch):
    monkeypatch.setattr(audio, "privacy_blocked", lambda: False)
    monkeypatch.setattr(audio, "_windows_input_level", lambda: (1.0, False))
    said = []
    monkeypatch.setattr(audio.time, "sleep", lambda _: None)
    assert audio.check_microphone("", said.append) == 1  # the stand-in sends nothing
    text = "\n".join(said)
    assert "Array (AMD) [raw]" in text and "Array (AMD) [processed]" in text and "Verdict (silent)" in text


# Talk keys
def test_key_finder_reports_what_it_saw():
    down, now, finder = {0x0D}, [0.0], []  # Enter still held from pressing the button

    def press(*keys, after=0.0):
        down.clear(), down.update(keys)
        now[0] += after
        return finder[-1].poll()

    def new():
        finder.append(KeyFinder(lambda vk: vk in down, lambda: now[0], lambda vk: f"key{vk}"))

    new()
    assert press(0x0D) is None and press() is None
    assert press(0x77) is None and press(0x77, after=1) is None
    found = press(after=0.1)
    assert found.value == "f8" and "both seen" in found.text
    new()
    press(0xA3, 0x11), press(0xA3, 0x11, after=1)
    assert press().value == "right_ctrl"
    new()
    press(0x13)
    assert press(after=0.05).value == ""  # let go at once: holding can't be seen
    new()
    press(0x41), press(0x41, after=1)
    assert "typing" in press().text
    new()
    press(0x86), press(0x86, after=1)
    assert press().value == "vk:134"
    new()
    assert press(after=FIND_S - 1) is None and "received nothing" in press(after=2).text
    new()
    finder[-1].other.append("an HP hotkey event (1, 2)")
    found = press(after=FIND_S + 1)
    assert found.value == "" and "HP hotkey event" in found.text


def test_found_keys_work_as_talk_keys():
    k = Keys(ptt_key="vk:134")
    k.step(0, 134), k.step(0.4, 134), k.step(1)
    assert k.log == ["press", False]
    assert talk_key(Config(ptt_key="vk:nonsense"))[0] == "Alt"
    assert key_name(0x13) == "Pause"  # Windows' own lookup calls it Right Ctrl


def test_caps_lock_taps_still_switch_capitals_and_holds_leave_them_alone():
    k, taps = Keys(ptt_key="caps_lock"), []
    k.ptt._tap = taps.append
    k.step(0, 0x14), k.step(0.1, 0x14), k.step(0.1)  # a tap: Windows switches, Molly stays out
    assert k.log == [] and taps == []
    k.step(1, 0x14), k.step(0.4, 0x14), k.step(1)
    assert k.log == ["press", False] and taps == [0x14]


def test_no_talking_while_choosing_a_key():
    k = Keys()
    k.ptt.paused = True
    k.step(0, 0xA4), k.step(1, 0xA4)
    assert k.log == []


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


def test_find_my_key_window_and_level_meter(qt, monkeypatch):
    from molly.ui import settings
    from molly.ui.pages import LevelMeter
    meter = LevelMeter()
    meter.show_level(0.01)
    meter.resize(200, 14)
    assert round(meter.db) == -40 and not meter.grab().isNull()
    monkeypatch.setattr(settings, "watch_raw_input", lambda hwnd: True)
    monkeypatch.setattr(settings, "MakerEvents", lambda: SimpleNamespace(poll=lambda: ""))
    down, now = set(), [0.0]
    monkeypatch.setattr(settings, "KeyFinder", lambda: KeyFinder(lambda vk: vk in down, lambda: now[0], lambda vk: "F8"))
    dialog = settings.KeyDialog(None)
    dialog.start()
    down.add(0x77), dialog._tick()
    now[0] += 1
    down.clear(), dialog._tick()
    assert dialog.value == "f8" and dialog.use.isEnabled() and "F8" in dialog.text.text()
    dialog.done(0)
