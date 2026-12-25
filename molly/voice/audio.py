"""Audio devices: choosing them, opening them safely, and judging what a microphone sent."""
from __future__ import annotations

import ctypes
import logging
import re
import threading
import time
import winreg
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

import numpy as np

log = logging.getLogger(__name__)
_lock = threading.RLock()
_open_streams = 0

# Levels are in decibels below full scale (dBFS), measured over 30 ms windows. The level
# display and the checks use these same numbers, so what moves on screen is what is judged.
WINDOW = 480  # samples: 30 ms at 16 kHz
SILENT_DB = -80.0  # nothing louder than this is no signal at all (a real room is near -65)
LOUD_DB = -45.0  # speech at least this loud is loud enough
STANDOUT_DB = 9.0  # quieter speech must be this far above the background to be worth recognising
TARGET_DB = -23.0  # quiet speech is raised to this before recognition
MAX_GAIN_DB = 36.0
METER_DB = -70.0  # the left end of the level display; the right end is 0

# Ways to open a WASAPI microphone, best first: (stream option, stream category). Windows'
# ordinary path runs the laptop maker's noise suppression, which can cut quiet or distant
# speech to silence. "Raw" asks for the signal before that; "speech" is the next best.
MODES = (("raw", 1, 0), ("speech", 0, 9), ("processed", 0, 0))


def _sd():
    import sounddevice  # slow to import, so only when needed
    return sounddevice


def refresh() -> bool:
    """Notice devices plugged in since startup. Does nothing while audio is in use."""
    with _lock:
        if _open_streams:
            return False
        sd = _sd()
        sd._terminate()  # PortAudio only lists devices when it starts
        sd._initialize()
        return True


def _plain(name: str) -> str:
    """A name that stays the same across ports: Windows adds "2- " and the like when one moves."""
    return re.sub(r"\(\d+- ", "(", name).strip()


def _wasapi_inputs(sd) -> list[tuple[int, str]]:
    apis = sd.query_hostapis()
    return [(i, d["name"]) for i, d in enumerate(sd.query_devices())
            if d["max_input_channels"] > 0 and "WASAPI" in apis[d["hostapi"]]["name"]]


def inputs() -> list[str]:
    """Each connected microphone once."""
    with _lock:
        return list({_plain(name): name for _, name in _wasapi_inputs(_sd())}.values())


def default_input_name() -> str:
    with _lock:
        sd = _sd()
        for api in sd.query_hostapis():
            if "WASAPI" in api["name"] and api["default_input_device"] >= 0:
                return sd.query_devices(api["default_input_device"])["name"]
    return ""


def _find(direction: str) -> int | None:
    """The "Sound Mapper", which follows the Windows default as headsets come and go."""
    for index, d in enumerate(_sd().query_devices()):
        if d[f"max_{direction}_channels"] > 0 and d["name"].startswith("Microsoft Sound Mapper"):
            return index
    return None


@dataclass
class Opened:
    stream: Any
    device: str  # the microphone actually in use
    mode: str  # raw | speech | processed
    note: str = ""  # said to the user when this isn't the microphone they chose


def _attempts(sd, chosen: str, modes: tuple) -> Iterator[tuple[int | None, str, str, Any]]:
    """(device, name, mode, extra settings) to try, best first."""
    found = _wasapi_inputs(sd)
    default = default_input_name()
    wanted = _plain(chosen or default)
    match = next(((i, n) for i, n in found if _plain(n) == wanted), None)
    if chosen and not match:
        wanted = _plain(default)
        match = next(((i, n) for i, n in found if _plain(n) == wanted), None)
    if match:
        for mode, option, category in modes:
            extra = sd.WasapiSettings(auto_convert=True)
            try:
                extra._streaminfo.streamOption, extra._streaminfo.streamCategory = option, category
            except AttributeError:  # an older sounddevice
                if mode != "processed":
                    continue
            yield match[0], match[1], mode, extra
    mapper = _find("input")
    if mapper is not None:
        yield mapper, default or (match[1] if match else "The microphone"), "processed", None


def open_input(chosen: str, rate: int, callback, modes: tuple = MODES) -> Opened:
    """Start a microphone stream on the chosen device, or else on the Windows default.

    Raises LookupError when no microphone is connected.
    """
    global _open_streams
    with _lock:
        refresh()  # so unplugged, returned and newly default devices are noticed
        sd, error = _sd(), None
        for device, name, mode, extra in _attempts(sd, chosen, modes):
            try:
                stream = sd.InputStream(samplerate=rate, channels=1, dtype="float32", device=device,
                                        extra_settings=extra, callback=callback)
                try:
                    stream.start()
                except Exception:
                    stream.close()
                    raise
            except Exception as exc:
                log.info("Could not open %s (%s): %s", name, mode, exc)
                error = exc
                continue
            _open_streams += 1
            note = (f"{chosen} isn't connected, so I'm using {name}."
                    if chosen and _plain(chosen) != _plain(name) else "")
            return Opened(stream, name, mode, note)
        if error:
            raise error
        raise LookupError("no microphone")


def close_input(stream: Any) -> None:
    global _open_streams
    with _lock:
        _open_streams -= 1
        try:
            stream.stop()
        finally:
            stream.close()


@contextmanager
def output(rate: int) -> Iterator[Any]:
    """A speaker stream on the current default output. Aborting it cuts sound immediately."""
    global _open_streams
    with _lock:
        device = _find("output")
        stream = _sd().OutputStream(samplerate=rate, channels=1, dtype="int16", device=device)
        stream.start()
        _open_streams += 1
    try:
        yield stream
        if stream.active:
            stream.stop()  # waits for what has been written to finish playing
    finally:
        with _lock:
            _open_streams -= 1
            stream.close()


def read_file(path: str, rate: int, limit_s: float) -> np.ndarray:
    """The start of any common audio or video file, as mono float samples."""
    import av  # installed with faster-whisper

    resampler, pieces, total = av.AudioResampler(format="flt", layout="mono", rate=rate), [], 0
    with av.open(path) as container:
        for frame in container.decode(audio=0):
            for part in resampler.resample(frame):
                pieces.append(part.to_ndarray().reshape(-1))
                total += len(pieces[-1])
            if total >= limit_s * rate:
                break
    pieces += [part.to_ndarray().reshape(-1) for part in resampler.resample(None)]
    return np.concatenate(pieces)[:int(limit_s * rate)] if pieces else np.zeros(0, dtype=np.float32)


# Measuring and judging a recording
@dataclass
class Sound:
    speech: float  # the level of the louder parts, which is where speech is
    floor: float  # the background: the level of the quieter parts
    peak: float  # the loudest moment


def decibels(rms) -> Any:
    return 20 * np.log10(np.maximum(rms, 1e-9))


def measure(audio: np.ndarray) -> Sound:
    if not len(audio):
        return Sound(-180.0, -180.0, -180.0)
    count = max(1, len(audio) // WINDOW)
    levels = decibels([np.sqrt(np.mean(np.square(part, dtype=np.float64)))
                       for part in np.array_split(audio, count)])
    return Sound(float(np.percentile(levels, 95)), float(np.percentile(levels, 10)), float(levels.max()))


def meter(db: float) -> float:
    """Where a level sits on the display, from 0 to 1."""
    return float(min(1.0, max(0.0, 1 - db / METER_DB)))


def worth_recognising(sound: Sound) -> bool:
    """False for silence, and for faint sound that is all background: recognising it invents words."""
    return sound.peak >= SILENT_DB and (sound.speech >= LOUD_DB or sound.speech - sound.floor >= STANDOUT_DB)


def boost(audio: np.ndarray) -> np.ndarray:
    """Quiet speech raised to a normal level. Loud enough recordings are left alone."""
    sound = measure(audio)
    if sound.speech >= LOUD_DB or not worth_recognising(sound):
        return audio
    gain = 10 ** (min(TARGET_DB - sound.speech, MAX_GAIN_DB) / 20)
    return np.clip(audio * gain, -1.0, 1.0).astype(np.float32)


@dataclass
class MicReport:
    kind: str  # ok | unavailable | silent | quiet | unclear
    text: str


BLOCKED = ("Windows is blocking microphone access. Turn it on in Settings > Privacy & security > Microphone, "
           "including \"Let desktop apps access your microphone\".")


def diagnose(audio: np.ndarray, device: str = "", heard: str | None = None, unsure: bool = False,
             mode: str = "raw") -> MicReport:
    """Judge a recording in which the user was speaking.

    `heard` is what recognition made of it, or None when only the level is being checked.
    """
    sound = measure(audio)
    name = device or default_input_name() or "The microphone"
    if sound.peak < SILENT_DB:
        if privacy_blocked():
            return MicReport("unavailable", BLOCKED)
        return MicReport("silent", _why_silent(name, sound, mode, follows_default=device in ("", default_input_name())))
    if heard and not unsure:
        return MicReport("ok", f"{name} is working: {sound.speech:.0f} dB.")
    maybe = f" I may have heard “{heard}”, so I didn't act on it." if heard else ""
    if sound.speech < LOUD_DB:
        start = ("Only faint background noise came through" if not worth_recognising(sound)
                 else "That was too quiet to recognise well")
        return MicReport("quiet", f"{start}: {sound.speech:.0f} dB, and speech needs about {LOUD_DB:.0f} dB. The level "
                                  f"bar can move and still be too quiet. Move closer or speak up, or raise the input "
                                  f"volume in Windows Settings > System > Sound.{maybe}")
    if heard is None:
        return MicReport("ok", f"{name} is loud enough: {sound.speech:.0f} dB.")
    if heard:
        return MicReport("unclear", f"I'm not sure what you said.{maybe} Please say it again.")
    return MicReport("unclear", f"The sound was clear ({sound.speech:.0f} dB), but I didn't catch any words. "
                                "Try again, a little slower.")


def _why_silent(name: str, sound: Sound, mode: str, follows_default: bool) -> str:
    """Only what was measured, or what Windows reports, and what to try next."""
    text = f"{name} sent only silence (loudest moment {max(sound.peak, -120):.0f} dB)."
    if follows_default:
        try:
            volume, muted = _windows_input_level()
            if muted:
                return f"{text} It is muted in Windows. Unmute it in Settings > System > Sound > Input."
            if volume < 0.02:
                return f"{text} Its volume is at zero in Windows Settings > System > Sound > Input. Turn it up."
        except Exception as exc:
            log.info("Could not read the Windows microphone level: %s", exc)
    if mode == "processed":
        text += " Windows noise suppression may have removed your voice."
    return f"{text} Check its input volume in Windows Settings > System > Sound, or choose another microphone."


def check_microphone(chosen: str, say=print) -> int:
    """Numbers and device names only, to paste into a bug report. Nothing is kept or recognised."""
    rate = 16_000
    refresh()
    say(f"Windows privacy blocks the microphone: {'yes' if privacy_blocked() else 'no'}")
    say(f"Windows default: {default_input_name() or 'none'}")
    say(f"Chosen in Molly: {chosen or 'Windows default'}")
    say("Connected: " + ("; ".join(inputs()) or "none"))
    try:
        volume, muted = _windows_input_level()
        say(f"Default input volume: {volume:.0%}{', muted' if muted else ''}")
    except Exception as exc:
        say(f"Default input volume: unreadable ({exc})")
    say(f"Loud enough: {LOUD_DB:.0f} dB. Silence: below {SILENT_DB:.0f} dB.")
    say("Now speak normally until it says done (two 3 second recordings).")
    failed = 0
    for processed in (False, True):
        blocks: list[np.ndarray] = []
        try:
            opened = open_input(chosen, rate, lambda data, *_: blocks.append(data[:, 0].copy()),
                                MODES[-1:] if processed else MODES)
        except Exception as exc:
            say(f"Could not open the microphone: {type(exc).__name__}: {exc}")
            return 1
        time.sleep(3)
        close_input(opened.stream)
        audio = np.concatenate(blocks) if blocks else np.zeros(0, dtype=np.float32)
        sound = measure(audio)
        say(f"{opened.device} [{opened.mode}]: speech {sound.speech:.0f} dB, background {sound.floor:.0f} dB, "
            f"peak {sound.peak:.0f} dB, exact zeros {np.mean(audio == 0) if len(audio) else 1:.0%}, "
            f"{len(audio) / rate:.1f} s")
        if not processed:
            report = diagnose(audio, opened.device, mode=opened.mode)
            say(f"Verdict ({report.kind}): {report.text}")
            failed = int(report.kind != "ok")
    say("Done. Nothing was saved.")
    return failed


def privacy_blocked() -> bool:
    path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for key in (path, path + r"\NonPackaged"):
            try:
                with winreg.OpenKey(hive, key) as k:
                    if winreg.QueryValueEx(k, "Value")[0] == "Deny":
                        return True
            except OSError:
                pass
    return False


def _windows_input_level() -> tuple[float, bool]:
    """(volume 0 to 1, muted) for the default microphone, from the Windows Core Audio API."""
    import comtypes
    import comtypes.client
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    def skip(count: int) -> list:  # methods we don't call, declared to keep the table in order
        return [COMMETHOD([], HRESULT, f"_unused{i}") for i in range(count)]

    out = ctypes.POINTER

    class Volume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [*skip(6), COMMETHOD([], HRESULT, "GetLevel", (["out"], out(ctypes.c_float))),
                     *skip(5), COMMETHOD([], HRESULT, "GetMute", (["out"], out(ctypes.c_int)))]

    class Device(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [COMMETHOD([], HRESULT, "Activate", (["in"], out(GUID)), (["in"], ctypes.c_uint),
                               (["in"], ctypes.c_void_p), (["out"], out(out(IUnknown))))]

    class Devices(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [*skip(1), COMMETHOD([], HRESULT, "GetDefault", (["in"], ctypes.c_uint),
                                         (["in"], ctypes.c_uint), (["out"], out(out(Device))))]

    comtypes.CoInitialize()
    devices = comtypes.client.CreateObject(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), interface=Devices)
    volume = devices.GetDefault(1, 0).Activate(Volume._iid_, 23, None).QueryInterface(Volume)
    return volume.GetLevel(), bool(volume.GetMute())
