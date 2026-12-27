"""User settings, stored as plain JSON in <data dir>/config.json."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

log = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    path = Path(os.environ.get("MOLLY_DATA") or PROJECT_ROOT / "data")
    path.mkdir(parents=True, exist_ok=True)
    return path


def models_dir() -> Path:
    """Speech models live with the project, even with a custom data dir. MOLLY_MODELS points elsewhere."""
    return Path(os.environ.get("MOLLY_MODELS") or PROJECT_ROOT / "data" / "models")


@dataclass
class Config:
    # Language model
    ollama_url: str = "http://127.0.0.1:11434"
    model: str = "qwen3:8b"
    context_tokens: int = 8192
    keep_alive: str = "30m"  # how long Ollama keeps the model in GPU memory
    preload_model: bool = True  # load at launch, because a cold start is slow
    # Push to talk
    push_to_talk: bool = True
    ptt_key: str = "alt"  # see TALK_KEYS in voice/hotkey.py
    ptt_hold_ms: int = 300  # shorter holds are treated as ordinary Alt use
    max_recording_s: int = 60
    microphone: str = ""  # a device name, or empty to follow the Windows default
    # Speech
    whisper_model: str = "small.en"
    speak: str = "voice"  # voice (reply aloud when you spoke) | always | off
    silent: bool = False  # for classes: never speak, whatever `speak` says
    voice: str = "en_GB-cori-medium"  # a Piper voice, "sapi" for the Windows voice, or "custom"
    fallback_voice: str = "en_GB-cori-medium"  # used while the custom voice loads, or if it fails
    custom_voice_idle_min: int = 5  # unload the custom voice from the GPU after this long unused
    speech_rate: float = 1.0  # Piper and Windows voices only
    # Floating overlay
    overlay: str = "always"  # always | background (only when Molly's window isn't in front) | never
    overlay_position: str = "top"  # top | top_left | top_right | bottom
    overlay_screen: str = "cursor"  # cursor (the screen the pointer is on) | primary
    animations: bool = True
    command_key: str = "Ctrl+Shift+Space"  # opens the typed command box; empty turns it off
    # Phone
    phone_sync: bool = False  # listen for the paired phone on the home network and Tailscale
    phone_port: int = 47821
    # Checks and notifications. Times are 24-hour; empty turns one off
    quiet_from: str = "22:30"
    quiet_to: str = "07:30"
    briefing_at: str = "08:00"
    review_at: str = "21:00"
    update_check: bool = True  # look for a new version once a day; installing always waits for the user
    # School. Links and passwords are in Windows Credential Manager, not here
    school_email: str = "off"  # off | outlook (classic, on this computer) | imap
    school_address: str = ""  # the account to read; empty means Outlook's main one
    school_server: str = ""  # imap only
    school_domains: str = ""  # comma separated; mail from these counts as school mail
    # Business
    meta_account: str = ""  # digits of the ad account id. Its token is in Windows Credential Manager, not here
    meta_changes: bool = False  # let Molly ask to change ad spending; every change still needs approval
    sheet_file: str = ""  # an .xlsx or .csv file, only ever read
    sheet_tab: str = ""  # empty means the first one
    sheet_date: str = ""  # column headings. Empty means Molly's guess, "-" means there is none
    sheet_amount: str = ""
    sheet_product: str = ""
    sheet_order: str = ""
    # Claude Code. Both are off until the user turns them on
    claude_history: bool = False  # read the sessions stored on this computer
    claude_work: bool = False  # start sessions, using the Claude subscription's limits
    claude_notices: bool = True  # say when a session that worked for long has finished
    claude_folder: str = ""  # where new projects go; empty means Documents/Molly projects
    claude_parallel: int = 2
    claude_timeout_min: int = 45

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or data_dir() / "config.json"
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("expected a JSON object")
        except (OSError, ValueError) as exc:
            log.warning("Ignoring unreadable config %s: %s", path, exc)
            return cls()
        defaults = asdict(cls())
        clean = {}
        for f in fields(cls):
            if f.name not in raw:
                continue
            value, default = raw[f.name], defaults[f.name]
            if isinstance(default, float) and type(value) is int:
                value = float(value)
            if type(value) is type(default):
                clean[f.name] = value
            else:
                log.warning("Ignoring config value %s=%r (wrong type)", f.name, value)
        return cls(**clean)

    def save(self, path: Path | None = None) -> None:
        path = path or data_dir() / "config.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        tmp.replace(path)
