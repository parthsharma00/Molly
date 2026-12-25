"""Audio devices: choosing them, opening them safely, and explaining a silent microphone."""
from __future__ import annotations

import ctypes
import logging
import threading
import winreg
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

import numpy as np

log = logging.getLogger(__name__)
_lock = threading.RLock()
_open_streams = 0

DEAD_PEAK = 0.003  # below this there is no real signal, even if a few stray samples get through
QUIET_PEAK = 0.02  # speech at normal distance is well above this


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


def inputs() -> list[str]:
    """Names of connected microphones."""
    with _lock:
        sd = _sd()
        apis = sd.query_hostapis()
        return list(dict.fromkeys(
            d["name"] for d in sd.query_devices()
            if d["max_input_channels"] > 0 and "WASAPI" in apis[d["hostapi"]]["name"]))


def default_input_name() -> str:
    with _lock:
        sd = _sd()
        for api in sd.query_hostapis():
            if "WASAPI" in api["name"] and api["default_input_device"] >= 0:
                return sd.query_devices(api["default_input_device"])["name"]
    return ""


def _find(direction: str, name: str = "") -> tuple[int | None, Any]:
    """(device, extra settings) for a named device, or for the current Windows default.

    The "Sound Mapper" follows the Windows default as headsets come and go. PortAudio's own
    default is fixed at startup.
    """
    sd = _sd()
    apis = sd.query_hostapis()
    for index, d in enumerate(sd.query_devices()):
        if d[f"max_{direction}_channels"] <= 0:
            continue
        if name:
            if d["name"] == name and "WASAPI" in apis[d["hostapi"]]["name"]:
                return index, sd.WasapiSettings(auto_convert=True)
        elif d["name"].startswith("Microsoft Sound Mapper"):
            return index, None
    if name:
        raise LookupError(name)
    return None, None


def open_input(name: str, rate: int, callback) -> Any:
    """Start a microphone stream. Raises LookupError if the chosen one is not connected."""
    global _open_streams
    with _lock:
        try:
            device, extra = _find("input", name)
        except LookupError:
            if not refresh():
                raise
            device, extra = _find("input", name)
        stream = _sd().InputStream(samplerate=rate, channels=1, dtype="float32", device=device,
                                   extra_settings=extra, callback=callback)
        try:
            stream.start()
        except Exception:
            stream.close()
            raise
        _open_streams += 1
        return stream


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
        device, _ = _find("output")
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


# Working out why a microphone is silent
@dataclass
class MicReport:
    kind: str  # ok | quiet | silent
    text: str


def diagnose(audio: np.ndarray, device: str = "") -> MicReport:
    """Explain a recording in which the user was speaking."""
    peak = float(np.abs(audio).max()) if len(audio) else 0.0
    name = device or default_input_name() or "The microphone"
    if peak >= QUIET_PEAK:
        return MicReport("ok", f"{name} is working.")
    if peak >= DEAD_PEAK:
        return MicReport("quiet", f"{name} is working but very quiet. Move closer, or raise its volume in Windows "
                                  "Settings > System > Sound > Input.")
    return MicReport("silent", _why_silent(name, follows_default=device in ("", default_input_name())))


def _why_silent(name: str, follows_default: bool) -> str:
    if privacy_blocked():
        return ("Windows is blocking microphone access. Turn it on in Settings > Privacy & security > Microphone, "
                "including \"Let desktop apps access your microphone\".")
    if follows_default:
        try:
            volume, muted = _windows_input_level()
            if muted:
                return f"{name} is muted in Windows. Unmute it in Settings > System > Sound > Input."
            if volume < 0.02:
                return f"{name} is turned down to zero in Windows Settings > System > Sound > Input."
        except Exception as exc:
            log.info("Could not read the Windows microphone level: %s", exc)
    return (f"{name} is sending no sound at all, although Windows says it is on. The usual cause is a microphone "
            "mute key on the keyboard (often with a small light), or a headset's own mute switch. Press it and test "
            "again. If that doesn't help, choose another microphone.")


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
