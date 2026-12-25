"""What every chat export has in common: opening a ZIP or folder, and the messages found inside.

Files are read as streams. Nothing is extracted, an archive is never held in memory, and names
inside one are only used to look things up, never as paths on this computer.
"""
from __future__ import annotations

import hashlib
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Callable

MAX_FILE, MAX_TOTAL = 2_000_000_000, 20_000_000_000
MARKS = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\ufeff\u2068\u2069"))
DAMAGED = (OSError, zipfile.BadZipFile, EOFError, NotImplementedError, zlib.error)
KINDS = {"image": "jpg jpeg png gif heic", "video": "mp4 mov 3gp mkv", "audio": "ogg oga m4a mp3 aac wav amr flac",
         "voice": "opus", "sticker": "webp", "contact": "vcf"}
KIND_OF = {ext: kind for kind, exts in KINDS.items() for ext in exts.split()}
PICTURES = ("image", "video", "sticker")  # large, and only copied when asked for


class ImportProblem(Exception):
    """An export that can't be read, explained for the user. Never names a chat."""


@dataclass
class Entry:
    name: str  # the file name only, never its folder
    size: int
    open: Callable[[], BinaryIO]
    folder: str = ""  # where it is inside the export, which tells conversations apart


@dataclass
class Message:
    sent_at: str = ""  # local time with no zone, because exports don't say which zone they use
    sender: str = ""
    text: str = ""
    kind: str = "text"  # text | media | share (a forwarded post, so not the sender's words) | system
    filename: str = ""
    media_kind: str = ""
    parts: tuple = ()

    @property
    def key(self) -> str:
        """Equal for the same message in overlapping exports. Media ignores the file name, because
        an export made without media doesn't have one."""
        body = f"\0{self.kind}" if self.kind in ("media", "share") else " ".join(self.text.split())
        return hashlib.sha256(f"{self.sent_at[:16]}|{self.sender}|{body}".encode()).hexdigest()[:32]


@dataclass
class Export:
    """One chat, ready to save."""
    name: str
    named: bool  # the export says which chat it is, rather than us guessing from the file name
    messages: list[Message]
    files: dict[str, Entry]
    notes: list[str] = field(default_factory=list)
    source: str = "whatsapp"  # or instagram
    thread: str = ""  # Instagram's own name for the conversation, the same in every export
    people: list[str] = field(default_factory=list)
    alone: bool = False  # the only chat in the export, so a file no message mentions must be from it


def media_kind(filename: str) -> str:
    folder, _, name = filename.rpartition("/")
    if folder.endswith("audio") or name.upper().startswith("PTT-"):  # Instagram keeps voice notes in audio/, as .mp4
        return "voice"
    if "sticker" in folder:
        return "sticker"
    kind = KIND_OF.get(name.rpartition(".")[2].lower(), "document")
    return "voice" if kind == "audio" and "-AUDIO-" in name.upper() else kind


def open_export(path: Path, check: Callable[[], None] = lambda: None) -> tuple[list[Entry], Callable[[], None]]:
    """Every file in a ZIP or folder. Call the returned function once the files are finished with."""
    if path.is_dir():
        found = []
        for p in path.rglob("*"):
            check()
            if p.is_file() and not p.is_symlink():
                folder = p.parent.relative_to(path).as_posix()
                found.append(Entry(p.name, p.stat().st_size, lambda p=p: open(p, "rb"), "" if folder == "." else folder))
        found.sort(key=lambda e: (e.folder, e.name))
        close = lambda: None  # noqa: E731
    else:
        try:
            archive = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise ImportProblem("This file isn't a readable ZIP. Export the chat again, or choose the extracted folder.") from exc
        infos = [i for i in archive.infolist() if not i.is_dir()]
        if any(i.flag_bits & 1 for i in infos):
            archive.close()
            raise ImportProblem("This ZIP has a password. Extract it first, then import the folder.")
        found, close = [], archive.close
        for i in infos:
            inside = PurePosixPath(i.filename.replace("\\", "/"))
            folder = inside.parent.as_posix()
            found.append(Entry(inside.name, i.file_size, lambda i=i: archive.open(i), "" if folder == "." else folder))
    if sum(e.size for e in found) > MAX_TOTAL:
        close()
        raise ImportProblem("This export is larger than 20 GB, so it was not opened.")
    return found, close


def read_all(entry: Entry, limit: int) -> bytes:
    """One small file, such as a page of messages."""
    try:
        with entry.open() as source:
            data = source.read(limit + 1)
    except DAMAGED as exc:
        raise ImportProblem("The messages in this export are damaged. Export the chat again.") from exc
    if len(data) > limit:
        raise ImportProblem("The messages in this export are too large to read.")
    return data
