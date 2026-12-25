"""Picks one of her voice notes as the recording Molly's custom voice is copied from.

One stretch of one recording is used, never several joined. It is saved through voice/clone.py, so
Settings > Voice shows, previews and removes it like any other recording.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .control import Token
from .persona import Persona
from .voice import clone
from .voice.audio import read_file
from .whatsapp import log_failure

RATE = 16_000
LOOK_S = 120  # only the start of a long recording is offered
MIN_S, BEST_S, MAX_S = 4.0, 8.0, 20.0
SOURCE = "Molly's voice note"


def judge(sound: np.ndarray, rate: int = RATE) -> dict[str, Any]:
    """How well a recording would do: seconds, score (0 to 100) and what is wrong with it."""
    seconds, frame = len(sound) / rate, int(rate * 0.03)
    if seconds < MIN_S:
        return {"seconds": round(seconds, 1), "score": 0, "problems": ["too short"]}
    pieces = sound[:len(sound) // frame * frame].reshape(-1, frame)
    levels = 20 * np.log10(np.sqrt((pieces ** 2).mean(axis=1)) + 1e-5)
    speech, noise = float(np.percentile(levels, 85)), float(np.percentile(levels, 10))
    clipped = float((np.abs(sound) >= 0.985).mean())
    score, problems = 100.0, []
    for wrong, cost, name in (
            (seconds < BEST_S, 6 * (BEST_S - seconds), "a little short"),
            (seconds > MAX_S, 10, "long, so trim it"),
            (speech < -32, 2.5 * (-32 - speech), "quiet"),
            (clipped > 0.0005, 35, "distorted"),
            (speech - noise < 25, 2.5 * (25 - speech + noise), "background noise, or no pauses")):
        if wrong:
            score -= cost
            problems.append(name)
    if speech < -55:
        score, problems = 0, ["almost silent"]
    return {"seconds": round(seconds, 1), "score": round(max(0.0, score)), "problems": problems}


def unjudged(persona: Persona) -> list[dict[str, Any]]:
    return [n for n in persona.notes() if not n["clip"]]


def judge_all(persona: Persona, folder: Path, token: Token, progress: Callable[..., None]) -> None:
    """Listen to each of her voice notes once, and remember how good it is."""
    persona._need_permission()
    notes = unjudged(persona)
    for n, note in enumerate(notes):
        token.check()
        progress("judging", f"Checking her voice notes, {n + 1} of {len(notes)}", n, len(notes))
        try:
            clip = judge(read_file(str(folder / note["path"]), RATE, LOOK_S))
        except Exception as exc:
            log_failure("Could not read a voice note", exc)
            clip = {"seconds": 0, "score": 0, "problems": ["could not be read"]}
        with persona.store.transaction():
            persona.store.db.execute("UPDATE wa_media SET clip=? WHERE id=?", (json.dumps(clip), note["id"]))


def candidates(persona: Persona) -> list[dict[str, Any]]:
    """Voice notes certain to be hers that could be used, best first."""
    if not persona.permission:
        return []
    rows = [{**n, "clip": json.loads(n["clip"])} for n in persona.notes() if n["clip"]]
    return sorted((r for r in rows if r["clip"]["score"] > 0), key=lambda r: -r["clip"]["score"])


def use(persona: Persona, folder: Path, media_id: str, start: float, end: float, words: str) -> None:
    """Make one stretch of one voice note the reference for Molly's custom voice."""
    persona._need_permission()
    note = next((n for n in persona.notes() if n["id"] == media_id), None)
    if note is None:
        raise clone.RecordingError("That voice note isn't certain to be hers.")
    if not words.strip():
        raise clone.RecordingError("Write down exactly what she says in this part.")
    if not MIN_S <= end - start <= MAX_S:
        raise clone.RecordingError(f"Choose between {MIN_S:.0f} and {MAX_S:.0f} seconds.")
    try:
        sound = read_file(str(folder / note["path"]), clone.REFERENCE_RATE, end)[int(start * clone.REFERENCE_RATE):]
    except Exception as exc:
        log_failure("Could not read a voice note", exc)
        raise clone.RecordingError("That voice note couldn't be read. The file may be damaged.") from exc
    peak = float(np.abs(sound).max()) if len(sound) else 0.0
    if len(sound) < (MIN_S - 0.1) * clone.REFERENCE_RATE or peak < 0.01:
        raise clone.RecordingError("That part is too short or almost silent.")
    when = f" from {datetime.fromisoformat(note['sent_at']):%d %b %Y}" if note["sent_at"] else ""
    clone.save_voice(sound * (0.9 / peak), words, SOURCE + when)


def in_use() -> bool:
    """The saved reference came from here, not from a file chosen in Settings."""
    saved = clone.saved_voice()
    return bool(saved) and saved["source"].startswith(SOURCE)
