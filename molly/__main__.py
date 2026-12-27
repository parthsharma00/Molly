"""Start Molly: `python -m molly`, or `python -m molly --check` to test the setup.

`python -m molly --check-mic` measures the microphone and prints numbers and device names only.
"""
from __future__ import annotations

import ctypes
import importlib
import logging
import logging.handlers
import os
import sys
import threading

from .config import Config, data_dir, models_dir

PACKAGES = {"PySide6.QtWidgets": "Desktop interface", "faster_whisper": "Speech recognition",
            "sounddevice": "Microphone and speaker", "piper_tts": "Natural voice", "comtypes": "Windows voice",
            "cryptography": "Phone sync", "segno": "Phone pairing code"}


def check() -> int:
    config, missing = Config.load(), False

    def report(ok: bool, name: str, detail: str = "") -> None:
        print(f"[{'ok' if ok else '--'}] {name}{': ' + detail if detail else ''}")

    for module, name in PACKAGES.items():
        try:
            importlib.import_module(module)
            report(True, name)
        except (ImportError, OSError) as exc:
            missing = missing or module == "PySide6.QtWidgets"
            report(False, name, f"{exc}. Run setup.cmd")
    from .llm import ModelUnavailable, Ollama
    try:
        Ollama(config).check()
        report(True, "Language model", config.model)
    except ModelUnavailable as exc:
        report(False, "Language model", str(exc))
    whisper = any((models_dir() / "whisper").glob(f"*{config.whisper_model}*"))
    report(whisper, "Speech recognition model", config.whisper_model if whisper else "Not downloaded. Run setup.cmd")
    name = config.fallback_voice if config.voice == "custom" else config.voice
    voice = name == "sapi" or (models_dir() / "piper" / f"{name}.onnx").exists()
    report(voice, "Voice", name if voice else "Not downloaded. Molly will use the Windows voice")
    from .voice.clone import CloneEngine
    problem = CloneEngine(config).problem()
    report(not problem, "Custom voice (optional)", problem or ("in use" if config.voice == "custom" else "ready, not in use"))
    print(f"\nData folder: {data_dir()}")
    print("Molly can't start until the desktop interface is installed." if missing else
          "Molly can start. Anything marked -- is unavailable, and the rest still works.")
    return int(missing)


def wait_for(pid: int) -> None:
    """After an update, let the old copy finish before this one opens the same data."""
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
    if handle:
        kernel.WaitForSingleObject(ctypes.c_void_p(handle), 60_000)
        kernel.CloseHandle(ctypes.c_void_p(handle))


def main() -> int:
    if "--after" in sys.argv[:-1] and (pid := sys.argv[sys.argv.index("--after") + 1]).isdigit():
        wait_for(int(pid))
    if "--check-mic" in sys.argv:
        try:
            from .voice.audio import check_microphone
            return check_microphone(Config.load().microphone)
        except (ImportError, OSError) as exc:
            print(f"Microphone support isn't installed: {exc}. Run setup.cmd")
            return 1
    if "--check" in sys.argv:
        return check()
    logs = data_dir() / "logs"
    logs.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=[
        logging.handlers.RotatingFileHandler(logs / "molly.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")])
    sys.excepthook = lambda *info: logging.critical("Unhandled error", exc_info=info)
    threading.excepthook = lambda a: logging.critical(
        "Unhandled error in %s", a.thread, exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    try:
        from .ui.app import run
    except ImportError as exc:
        logging.exception("Cannot start")
        ctypes.windll.user32.MessageBoxW(None, f"A required part is missing:\n{exc}\n\nRun setup.cmd in the Molly "
                                         "folder, then start Molly again.", "Molly", 0x10)
        return 1
    try:
        return run()
    except Exception as exc:
        logging.exception("Molly failed to start")
        ctypes.windll.user32.MessageBoxW(None, f"Molly could not start:\n{exc}\n\nDetails are in\n"
                                         f"{logs / 'molly.log'}", "Molly", 0x10)
        return 1


def start() -> None:
    """End the process outright, so no speech or audio thread can keep Molly alive or crash on the way out."""
    code = main()
    logging.shutdown()
    if sys.stdout:
        sys.stdout.flush()
    os._exit(code)


if __name__ == "__main__":
    start()
