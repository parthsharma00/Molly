"""Reads the conversations in an Instagram export, in either of its two formats.

One export holds every conversation of the account, so they are listed first, and only the chosen
ones are saved. HTML pages are read by their shape, because the class names in them change.
"""
from __future__ import annotations

import codecs
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import unquote

from .exports import MARKS, Entry, Export, ImportProblem, Message, media_kind, read_all

MAX_PAGE = 60_000_000
MAX_DEPTH = 200
PAGE = re.compile(r"message_(\d+)\.(html|json)", re.I)
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
WHEN = re.compile(r"(?:([a-z]{3,9})\.? (\d{1,2})|(\d{1,2})\.? ([a-z]{3,9})\.?),? (\d{4}),?(?: at)? "
                  r"(\d{1,2}):(\d{2})(?::(\d{2}))? ?(?:([ap])\.?m\.?)?", re.I)
_SYSTEM = (r"(?:changed the (?:theme|group|chat)|set (?:the|your|their|his|her|my|a) (?:nickname|quick reaction|theme|emoji)"
           r"|(?:named|left|created) the group|(?:added|removed) .+ (?:to|from) the group|unsent a message|pinned a message"
           r"|joined the (?:video chat|(?:audio |video )?call)|started an? (?:audio|video|voice)? ?(?:call|chat)"
           r"|missed (?:an?|your) .*(?:call|chat))")
_NOTICE = re.compile(r"(?:Reacted .{1,16} to (?:your|a|their|his|her) message|Liked (?:a|your) message"
                     r"|(?:Audio|Video|Voice) (?:call|chat) ended)\W*", re.I)


@dataclass
class Thread:
    id: str  # its folder inside the export
    pages: list[Entry] = field(default_factory=list)
    files: dict[str, Entry] = field(default_factory=dict)  # "audio/1.mp4" and so on

    def read(self, folder: str, check: Callable[[], None]) -> Export:
        """All its messages, oldest first. `folder` names the thread when the export itself is just that folder."""
        name, titles, people, groups, bad, broken = self.id.rpartition("/")[2] or folder, [], [], [], 0, 0
        for page in reversed(self.pages):  # message_1 is the newest page, and starts with its newest message
            check()
            try:
                data = read_all(page, MAX_PAGE)
                read = _read_json if page.name.lower().endswith("json") else _read_html
                title, members, found, unread = read(data, check)
            except (ImportProblem, ValueError, RecursionError):
                broken += 1
                continue
            titles.append(title)
            people += members
            groups += found[::-1]
            bad += unread
        messages = sorted((m for group in groups for m in group), key=lambda m: m.sent_at)
        for m in messages:
            if m.kind == "media" and m.filename and m.filename not in self.files and "/" in m.filename:
                m.filename = m.filename.rpartition("/")[2]
        if not messages:
            raise ImportProblem(
                "The dates in this export could not be read. In Instagram, choose JSON or set the language to English, "
                "then export again." if bad else "A conversation in this export is damaged or empty, so it could not be read.")
        notes = [f"{bad} message(s) had dates that could not be read and were left out."] if bad else []
        notes += [f"{broken} page(s) were damaged and left out."] if broken else []
        senders = [s for s, _ in Counter(m.sender for m in messages if m.sender).most_common()]
        title = next((t for t in titles if t), "") or re.sub(r"_\d+$", "", name) or "Instagram chat"
        return Export(title, True, messages, self.files, notes, "instagram", name, list(dict.fromkeys(senders + people)))


def find(entries: list[Entry]) -> list[Thread]:
    """Every conversation in the export. Its messages are not read yet."""
    threads: dict[str, Thread] = {}
    for e in entries:
        if PAGE.fullmatch(e.name):
            threads.setdefault(e.folder, Thread(e.folder)).pages.append(e)
    for e in entries:
        parent, _, last = e.folder.rpartition("/")
        if last and parent in threads and e.folder not in threads:
            threads[parent].files[f"{last}/{e.name}"] = e
    for t in threads.values():  # JSON says more than HTML, so use it when a folder has both
        t.pages = [p for p in t.pages if p.name.lower().endswith("json")] or t.pages
        t.pages.sort(key=lambda p: int(PAGE.fullmatch(p.name)[1]))
    return list(threads.values())


def _group(sender: str, at: str, text: str, media: list[str], shared: str) -> list[Message]:
    """One Instagram message, as the one or more messages Molly keeps for it."""
    text, name = text.strip(), rf"(?:{re.escape(sender)}|You)" if sender else "You"
    if re.fullmatch(rf"{name} sent an? (?:attachment|photo|video|voice message|link|post|reel|story|sticker|gif)\.?", text, re.I):
        text, shared = "", shared or "Shared something"
    if media:
        made = [Message(at, sender, kind="media", filename=f, media_kind=media_kind(f)) for f in media]
        made[0].text = text
        return made
    if text:
        system = _NOTICE.fullmatch(text) or re.match(rf"{name} {_SYSTEM}", text, re.I)
        return [Message(at, sender, text, "system" if system else "text")]
    return [Message(at, sender, shared, "share")] if shared else []


def _file(address: Any) -> str:
    """Which file of the export a link means: its folder and name. Empty for a web address."""
    if not isinstance(address, str) or not address or re.match(r"[a-z][a-z0-9+.\-]*:|//|#", address, re.I):
        return ""
    return "/".join(unquote(re.split(r"[?#]", address)[0]).replace("\\", "/").split("/")[-2:])


# JSON
def _mend(value: Any) -> str:
    """Instagram writes UTF-8 text as if each byte were a letter. Puts that right, and leaves good text alone."""
    if not isinstance(value, str):
        return ""
    try:
        value = value.encode("latin-1").decode("utf-8")
    except UnicodeError:
        pass
    return value.encode("utf-8", "replace").decode("utf-8").replace("\0", "").translate(MARKS)


def _read_json(data: bytes, check: Callable[[], None]) -> tuple[str, list[str], list[list[Message]], int]:
    page = json.loads(data.decode("utf-8-sig", errors="replace"))
    if not isinstance(page, dict) or not isinstance(page.get("messages"), list):
        raise ValueError("not a conversation")

    def rows(value: Any) -> list[dict]:
        return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []

    found, bad = [], 0
    for m in rows(page["messages"]):
        if m.get("is_unsent") is True:  # taken back by whoever wrote it, so not kept
            continue
        try:
            at = datetime.fromtimestamp(m["timestamp_ms"] / 1000).isoformat(timespec="seconds")
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            bad += 1
            continue
        media = [f for key in ("photos", "videos", "audio_files", "gifs", "files") for r in rows(m.get(key)) if (f := _file(r.get("uri")))]
        media += [f for r in rows([m.get("sticker")]) if (f := _file(r.get("uri")))]
        share = m.get("share") if isinstance(m.get("share"), dict) else {}
        shared = "\n".join(filter(None, (_mend(share.get("share_text")), _mend(share.get("link")))))
        group = _group(_mend(m.get("sender_name")).strip(), at, _mend(m.get("content")), media, shared)
        if "call_duration" in m:
            for one in group:
                one.kind = "system"
        if group:
            found.append(group)
    people = [n for p in rows(page.get("participants")) if (n := _mend(p.get("name")).strip())]
    return _mend(page.get("title")).strip(), people, found, bad


# HTML
class _Node:
    __slots__ = ("tag", "attrs", "inside")

    def __init__(self, tag: str, attrs: dict[str, str]):
        self.tag, self.attrs, self.inside = tag, attrs, []

    @property
    def nodes(self) -> list["_Node"]:
        return [n for n in self.inside if isinstance(n, _Node)]


EMPTY = {"br", "img", "meta", "link", "hr", "input", "source", "base", "wbr", "col", "area", "embed", "track", "param"}
MEDIA = {"img", "video", "audio"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


def _flat(node: _Node, media: list[str]) -> str:
    """The words in a piece of the page. Files go in `media`, and reactions (the only lists) are left out."""
    words, todo = [], [node]
    while todo:
        item = todo.pop()
        if isinstance(item, str):
            words.append(item)
            continue
        if item.tag in ("ul", "script", "style"):
            continue
        address = item.attrs.get("href" if item.tag == "a" else "src")
        if item.tag in MEDIA and not address:
            address = next((n.attrs.get("src") for n in item.nodes if n.tag == "source"), "")
        file = _file(address) if item.tag in MEDIA or item.tag == "a" else ""
        if file and file not in media:
            media.append(file)
        if file or item.tag in MEDIA:  # what is inside is only a caption such as "Click for audio"
            continue
        if item.tag in ("div", "p", "br", "li"):
            words.append("\n")
            todo.append("\n")
        todo.extend(reversed(item.inside))
    return re.sub(r"\s*\n\s*", "\n", "".join(words).translate(MARKS)).strip()


class _Page(HTMLParser):
    """A message is a box holding a heading with the sender, the content, and a last line that is only a date."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.found, self.bad = "", [], 0
        self.open = [_Node("", {})]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, {k: v or "" for k, v in attrs})
        self.open[-1].inside.append(node)
        if tag not in EMPTY and len(self.open) < MAX_DEPTH:
            self.open.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in EMPTY:
            self.handle_endtag(tag)

    def handle_data(self, data):
        self.open[-1].inside.append(data)

    def handle_endtag(self, tag):
        if any(n.tag == tag for n in self.open[1:]):
            while self._shut() != tag:
                pass

    def finish(self):
        self.close()
        while len(self.open) > 1:
            self._shut()

    def _shut(self) -> str:
        node = self.open.pop()
        if node.tag == "title" and not self.title:
            self.title = _flat(node, [])
        elif node.tag == "div" and self._message(node):
            self.open[-1].inside.pop()  # finished with, so a long page stays small in memory
        return node.tag

    def _message(self, box: _Node) -> bool:
        nodes = box.nodes
        named = bool(nodes) and nodes[0].tag in HEADINGS
        # Without a heading, a message from a deleted account can only be told by its class.
        if len(nodes) < 2 or not (named or "uiBoxWhite" in box.attrs.get("class", "")):
            return False
        last = " ".join(_flat(nodes[-1], []).split()) if not nodes[-1].nodes else ""
        if not (m := WHEN.fullmatch(last)):
            self.bad += (odd := named and len(nodes) == 3 and len(last) < 60 and bool(re.search(r"\d", last)))
            return odd
        try:
            hour = int(m[6]) % 12 + 12 * (m[9].lower() == "p") if m[9] else int(m[6])
            at = datetime(int(m[5]), MONTHS[(m[1] or m[4])[:3].lower()], int(m[2] or m[3]), hour, int(m[7]), int(m[8] or 0))
        except (KeyError, ValueError):
            self.bad += 1
            return True
        sender = " ".join(_flat(nodes[0], []).split()) if named else ""
        media: list[str] = []
        parts = [text for n in nodes[int(named):-1] for slot in _slots(n) if (text := _flat(slot, media))]
        text, shared = (parts[0], "\n".join(parts[1:])) if parts else ("", "")
        if group := _group(sender, at.isoformat(timespec="seconds"), text, media, shared):
            self.found.append(group)
        return True


def _slots(node: _Node) -> list[_Node]:
    """The content is a row of boxes: first the sender's own words, then details such as a shared post."""
    while len(node.nodes) == 1 and node.nodes[0].tag == "div" and not any(isinstance(i, str) and i.strip() for i in node.inside):
        node = node.nodes[0]
    boxes = node.nodes
    plain = any(isinstance(i, str) and i.strip() for i in node.inside)
    return boxes if len(boxes) > 1 and not plain and all(b.tag == "div" for b in boxes) else [node]


def _read_html(data: bytes, check: Callable[[], None]) -> tuple[str, list[str], list[list[Message]], int]:
    page, decode = _Page(), codecs.getincrementaldecoder("utf-8-sig")("replace")
    for start in range(0, len(data), 1 << 16):
        check()
        page.feed(decode.decode(data[start:start + (1 << 16)]))
    page.finish()
    return page.title, [], page.found, page.bad
