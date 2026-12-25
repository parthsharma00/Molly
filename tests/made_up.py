"""Writes made-up chat exports for the tests and samples. Run it to measure a large import:
python tests/made_up.py FOLDER MEGABYTES"""
import ctypes
import json
import os
import sys
import time
import zipfile
from ctypes import wintypes
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

ROOT = "your_instagram_activity/messages/inbox"


def message(sender, when, text="", audio=(), photos=(), shared="", reaction=""):
    return dict(sender=sender, when=datetime.fromisoformat(when), text=text, audio=audio, photos=photos, shared=shared, reaction=reaction)


def as_json(title, messages, thread):
    """One page in Instagram's JSON, with its UTF-8 written as if it were Latin-1."""
    bad = lambda text: text.encode().decode("latin-1")  # noqa: E731
    rows = []
    for m in reversed(messages):
        row = {"sender_name": bad(m["sender"]), "timestamp_ms": int(m["when"].timestamp() * 1000)}
        if m["text"]:
            row["content"] = bad(m["text"])
        for key, files, folder in (("audio_files", m["audio"], "audio"), ("photos", m["photos"], "photos")):
            if files:
                row[key] = [{"uri": f"{ROOT}/{thread}/{folder}/{f}"} for f in files]
        if m["shared"]:
            row["share"] = {"link": m["shared"]}
        if m["reaction"]:
            row["reactions"] = [{"reaction": bad(m["reaction"]), "actor": "Someone"}]
        rows.append(row)
    return json.dumps({"participants": [{"name": bad(n)} for n in dict.fromkeys(m["sender"] for m in messages)],
                       "messages": rows, "title": bad(title)})


def as_html(title, messages, thread, classes=True):
    """One page in Instagram's HTML, or the same without class names."""
    out = []
    for m in reversed(messages):
        files = "".join(f'<div><audio src="{ROOT}/{thread}/audio/{f}" controls><div>Click for audio</div></audio></div>' for f in m["audio"])
        files += "".join(f'<div><a href="{ROOT}/{thread}/photos/{f}"><img src="{ROOT}/{thread}/photos/{f}"/></a></div>' for f in m["photos"])
        share = f'<div><a href="{m["shared"]}">{m["shared"]}</a></div>' if m["shared"] else ""
        react = f'<div><ul class="_a6-q"><li><span>{m["reaction"]}Someone</span></li></ul></div>' if m["reaction"] else ""
        when = f"{m['when']:%b} {m['when'].day}, {m['when'].year} {m['when'].hour % 12 or 12}:{m['when']:%M %p}".replace("AM", "am").replace("PM", "pm")
        out.append(f'<div class="pam _3-95 _2ph- _a6-g uiBoxWhite noborder"><h2 class="_3-95 _2pim _a6-h _a6-i">{escape(m["sender"])}</h2>'
                   f'<div class="_3-95 _a6-p"><div><div></div><div>{escape(m["text"])}</div><div></div><div>{files}{share}</div>{react}</div></div>'
                   f'<div class="_3-94 _a6-o">{when}</div></div>')
    page = (f'<html><head><meta charset="utf-8"/><title>{escape(title)}</title><style>.a>b{{c:d}}</style></head><body><h1>{escape(title)}</h1>'
            f'<div role="main">{"".join(out)}</div><div><a href="message_1.html">1</a><a href="message_2.html">2</a></div></body></html>')
    if not classes:
        import re
        page = re.sub(r' class="[^"]*"', "", page)
    return page


def instagram_zip(path, threads, kind="html", files=()):
    """threads: {folder: (title, messages)}. files: {path inside the inbox: bytes}."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for thread, (title, messages) in threads.items():
            z.writestr(f"{ROOT}/{thread}/message_1.{kind}", (as_json if kind == "json" else as_html)(title, messages, thread))
        for name, data in dict(files).items():
            z.writestr(f"{ROOT}/{name}", data)
    return path


def big_whatsapp(path, megabytes, messages=13_600):
    """Shaped like a real export: one text, 70 voice notes, 450 photos, and the rest in videos."""
    start, lines, names = datetime(2024, 1, 1, 8), [], []
    names += [f"PTT-20240101-WA{i:04}.opus" for i in range(70)] + [f"IMG-20240101-WA{i:04}.jpg" for i in range(450)]
    names += [f"VID-20240101-WA{i:04}.mp4" for i in range(max(1, megabytes // 20))]
    for i in range(messages):
        body = f"{names[i // 10]} (file attached)" if i % 10 == 0 and i // 10 < len(names) else f"made up message number {i} about nothing"
        lines.append(f"{start + timedelta(hours=i):%d/%m/%Y, %H:%M} - {'Mei Lin' if i % 3 else 'Alex'}: {body}")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        z.writestr("WhatsApp Chat with Mei Lin.txt", "\n".join(lines))
        for name in names:
            blocks = {"opus": 0.04, "jpg": 0.1, "mp4": 20}[name.rpartition(".")[2]]
            with z.open(name, "w") as out:
                for _ in range(max(1, int(blocks))):
                    out.write(os.urandom(int(min(1, blocks) * 2**20)))
    return path


class _Counters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD), ("peak", ctypes.c_size_t), ("now", ctypes.c_size_t),
                *[(f"f{i}", ctypes.c_size_t) for i in range(6)]]


def memory():
    """(now, highest so far) for this process, in MB."""
    c = _Counters(cb=ctypes.sizeof(_Counters))
    query = ctypes.WinDLL("psapi").GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD]
    query(wintypes.HANDLE(-1), ctypes.byref(c), c.cb)
    return c.now / 2**20, c.peak / 2**20


def measure(folder, megabytes):
    """Import a big WhatsApp ZIP twice, without and with its photos and videos."""
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from molly.control import StopControl
    from molly.store import Store
    from molly.whatsapp import WhatsApp
    path = big_whatsapp(folder / "big.zip", megabytes)
    store = Store(folder / "big.db")
    app = WhatsApp(store, folder / "media", StopControl(), lambda *a: None, None)
    before, result = memory()[0], {"zip_mb": round(path.stat().st_size / 2**20)}
    for name, pictures in (("skipping", False), ("copying", True)):
        start = time.time()
        app.import_export(path, app.control.token(), pictures)
        result |= {f"{name}_s": round(time.time() - start, 1), f"{name}_growth_mb": round(memory()[1] - before)}
    result["messages"], result["skipped"] = app.counts()["messages"], len(app.skipped())
    store.close()
    print(json.dumps(result))


if __name__ == "__main__":
    measure(Path(sys.argv[1]), int(sys.argv[2]))
