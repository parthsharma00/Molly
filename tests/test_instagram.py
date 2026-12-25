import json
import logging
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from made_up import ROOT, as_html, as_json, instagram_zip, message

from molly import instagram
from molly.control import StopControl, Stopped
from molly.exports import ImportProblem
from molly.store import MIGRATIONS, SCHEMA_VERSION, Store
from molly.sync import export_changes
from molly.whatsapp import Transcript, WhatsApp

MEI, JO = "meilin_101", "jonas_202"
CHAT = [
    message("Mei Lin", "2026-12-20T09:00", "Good morning, did you sleep at all?"),
    message("Alex", "2026-12-20T09:01", "a <b>bold</b> </div><div> claim & \"quotes\""),
    message("Mei Lin", "2026-12-20T09:02", "hahaha caf\u00e9 at the lantern market 😂", reaction="❤"),
    message("Mei Lin", "2026-12-21T14:03", audio=["1.mp4"]),
    message("Mei Lin", "2026-12-21T14:04", photos=["2.jpg"]),
    message("Mei Lin", "2026-12-21T14:05", "Mei Lin sent an attachment.", shared="https://example.com/post"),
    message("Mei Lin", "2026-12-21T14:06", "Liked a message"),
    message("Alex", "2026-12-22T08:00", "the third longer message in this chat"),
]
SECRET = [message("Jonas Quokka", "2026-12-20T10:00", "zanzibar is the password"), message("Alex", "2026-12-20T10:01", "ok thimbleweed", audio=["9.mp4"])]
THREADS = {MEI: ("Mei Lin", CHAT), JO: ("Jonas Quokka", SECRET)}
FILES = {f"{MEI}/audio/1.mp4": b"voice", f"{MEI}/photos/2.jpg": b"photo", f"{JO}/audio/9.mp4": b"other voice"}


@pytest.fixture
def wa(tmp_path):
    store, said = Store(tmp_path / "m.db"), []
    app = WhatsApp(store, tmp_path / "media", StopControl(), lambda *a: said.append(a),
                   lambda path, token: (2.0, Transcript(path.read_bytes().decode())))
    app.said = said
    yield app
    store.close()


def load(wa, path, *threads, **more):
    ids = [f"{ROOT}/{t}" for t in threads or (MEI,)]
    return wa.import_export(path, wa.control.token(), threads=ids, **more)


def rows(wa):
    return [(m["sender"], m["sent_at"][:16], m["kind"], m["text"]) for m in wa.store.query("SELECT * FROM wa_message ORDER BY sent_at, position")]


@pytest.mark.parametrize("read", [
    lambda: instagram._read_json(as_json("Mei Lin", CHAT, MEI).encode(), lambda: None),
    lambda: instagram._read_html(as_html("Mei Lin", CHAT, MEI).encode(), lambda: None),
    lambda: instagram._read_html(as_html("Mei Lin", CHAT, MEI, classes=False).encode(), lambda: None)])
def test_every_format_gives_the_same_messages(read):
    title, _, found, bad = read()
    messages = [m for group in found[::-1] for m in group]
    assert (title, bad) == ("Mei Lin", 0)
    assert [m.kind for m in messages] == ["text", "text", "text", "media", "media", "share", "system", "text"]
    assert messages[1].text == CHAT[1]["text"] and messages[2].text == CHAT[2]["text"]  # no reaction in the text
    assert [m.sent_at[:16] for m in messages] == [f"{m['when']:%Y-%m-%dT%H:%M}" for m in CHAT]
    assert (messages[3].filename, messages[3].media_kind) == ("audio/1.mp4", "voice")
    assert (messages[4].filename, messages[4].media_kind) == ("photos/2.jpg", "image")


def test_dates_and_nested_markup():
    def one(when, body="<div>Hi<br>there <span>you <a href='https://e.com'>link</a></span></div>"):
        page = f"<title>T</title><div><h2>A</h2><div>{body}</div><div>{when}</div></div>"
        return instagram._read_html(page.encode(), lambda: None)
    for when in ("Dec 21, 2026 2:03 pm", "Dec 21, 2026, 2:03\u202fPM", "21 December 2026 14:03", "21 Dec 2026, 14:03:09"):
        [[m]] = one(when)[2]
        assert m.sent_at[:16] == "2026-12-21T14:03" and m.text == "Hi\nthere you link"
    assert one("21 dic. de 2026 a las 14:03")[3] == 1


@pytest.mark.parametrize("data", [b"", b"nonsense", b"{}", b'{"messages": 5}', b"[" * 100_000, b"\xff\xfe\x00", b"<div>" * 50_000,
                                  b"<div><h2>A</h2><div>unfinished", b'{"messages": [1, null, {"timestamp_ms": "x"}, {"timestamp_ms": 1e99}]}'])
@pytest.mark.parametrize("kind", ["html", "json"])
def test_broken_empty_and_hostile_pages(wa, tmp_path, data, kind):
    with zipfile.ZipFile(tmp_path / "x.zip", "w") as z:
        z.writestr(f"{ROOT}/a_1/message_1.{kind}", data)
    with pytest.raises(ImportProblem):
        load(wa, tmp_path / "x.zip", "a_1")
    assert wa.imports()[0]["status"] == "failed" and not rows(wa)


def test_odd_characters_and_paths_are_harmless(wa, tmp_path):
    page = {"title": "x", "messages": [{"sender_name": "A\ud83d", "timestamp_ms": 1766300000000, "content": "half \ud83d \0 emoji",
                                        "photos": [{"uri": "../../../../Windows/win.ini"}, {"uri": 5}, None]}]}
    with zipfile.ZipFile(tmp_path / "x.zip", "w") as z:
        z.writestr(f"{ROOT}/a_1/message_1.json", json.dumps(page))
        z.writestr("../../evil.html", "x")
    load(wa, tmp_path / "x.zip", "a_1", pictures=True)
    assert wa.media(spoken=False)[0]["state"] == "missing" and not list(tmp_path.parent.glob("evil*"))


def test_threads_are_listed_and_only_chosen_ones_leave_a_trace(wa, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    path = instagram_zip(tmp_path / "export.zip", THREADS, files=FILES)
    found = wa.find_threads(path, wa.control.token())
    assert [(f.name, f.people, f.messages, f.notes) for f in found] == [
        ("Mei Lin", ["Mei Lin", "Alex"], 8, 1), ("Jonas Quokka", ["Jonas Quokka", "Alex"], 2, 1)]
    assert not wa.imports()
    load(wa, path)
    assert {r[0] for r in rows(wa)} == {"Mei Lin", "Alex"}
    kept = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and p != path)
    said = (caplog.text + repr(wa.said) + json.dumps(export_changes(wa.store))).lower()
    for word in ("quokka", "zanzibar", "thimbleweed", "other voice", "jonas"):
        assert word.encode() not in kept.lower() and word not in said
    assert "mei lin" not in said and "lantern" not in said
    assert wa.find_threads(path, wa.control.token())[0].known


def test_photos_are_skipped_until_asked_for(wa, tmp_path):
    path = instagram_zip(tmp_path / "e.zip", THREADS, files=FILES)
    load(wa, path)
    assert wa.media(spoken=False) == [] and wa.counts()["problems"] == 0
    assert [(s["kind"], s["n"]) for s in wa.skipped()] == [("image", 1)]
    assert [p.read_bytes() for p in (tmp_path / "media").rglob("*") if p.is_file()] == [b"voice"]
    [again] = load(wa, path, pictures=True)
    assert (again["added"], wa.skipped()) == (0, [])
    load(wa, path)
    assert wa.skipped() == []  # leaving them out later doesn't lose what is here


def test_html_and_json_of_one_thread_are_not_doubled(wa, tmp_path):
    load(wa, instagram_zip(tmp_path / "h.zip", THREADS, "html", FILES))
    before = rows(wa)
    [again] = load(wa, instagram_zip(tmp_path / "j.zip", THREADS, "json", FILES))
    assert (again["added"], again["duplicates"]) == (0, 8) and rows(wa) == before
    assert len(wa.media(spoken=True)) == 1


def test_times_from_another_zone_are_lined_up(wa, tmp_path):
    from datetime import timedelta
    load(wa, instagram_zip(tmp_path / "j.zip", THREADS, "json", FILES))
    moved = [{**m, "when": m["when"] - timedelta(hours=13, minutes=30)} for m in CHAT]
    [again] = load(wa, instagram_zip(tmp_path / "h.zip", {MEI: ("Mei Lin", moved)}, "html", FILES))
    assert again["added"] == 0 and "time zone" in again["note"]


def test_chats_of_the_two_apps_stay_apart_and_search_finds_both(wa, tmp_path):
    with zipfile.ZipFile(tmp_path / "w.zip", "w") as z:
        z.writestr("WhatsApp Chat with Mei Lin.txt", "20/12/2026, 09:00 - Mei Lin: see the lantern\n")
    wa.import_export(tmp_path / "w.zip", wa.control.token())
    load(wa, instagram_zip(tmp_path / "h.zip", THREADS, files=FILES))
    assert len(wa.store.query("SELECT * FROM wa_chat")) == 2 and len(wa.search("lantern")) == 2


def test_folders_work_and_a_thread_folder_alone(wa, tmp_path):
    with zipfile.ZipFile(instagram_zip(tmp_path / "e.zip", THREADS, files=FILES)) as z:
        z.extractall(tmp_path / "out")
    assert len(wa.find_threads(tmp_path / "out", wa.control.token())) == 2
    [one] = wa.find_threads(tmp_path / "out" / ROOT / MEI, wa.control.token())
    [result] = wa.import_export(tmp_path / "out" / ROOT / MEI, wa.control.token(), threads=[one.id])
    assert result["added"] == 8 and wa.media(spoken=True)[0]["state"] == "present"
    assert load(wa, tmp_path / "e.zip")[0]["added"] == 0


@pytest.mark.parametrize("stage", ["reading", "copying", "saving"])
def test_stopping_leaves_no_half_saved_chat(wa, tmp_path, stage):
    path, token = instagram_zip(tmp_path / "e.zip", THREADS, files=FILES), wa.control.token()
    wa.emit = lambda name, data: wa.control.stop() if data["stage"] == stage else None
    with pytest.raises(Stopped):
        wa.import_export(path, token, threads=[f"{ROOT}/{MEI}"])
    assert not rows(wa) and not wa.store.query("SELECT * FROM wa_chat") and wa.imports()[0]["status"] == "stopped"
    assert not [p for p in (tmp_path / "media").rglob("*") if p.is_file()]


def test_deleting_one_import_or_everything(wa, tmp_path):
    first, second = load(wa, instagram_zip(tmp_path / "e.zip", THREADS, files=FILES), MEI, JO)
    wa.transcribe_pending(wa.control.token())
    assert wa.search("voice")
    assert wa.remove(second["id"]) == 0
    assert {r[0] for r in rows(wa)} == {"Mei Lin", "Alex"} and len(wa.media(spoken=True)) == 1
    wa.remove(None)
    for table in ("wa_chat", "wa_import", "wa_message", "wa_media", "wa_suggestion", "wa_fts"):
        assert not wa.store.query(f"SELECT * FROM {table}")
    assert not [p for p in (tmp_path / "media").rglob("*") if p.is_file()]
    left = b"".join((tmp_path / n).read_bytes() for n in ("m.db", "m.db-wal"))
    assert b"lantern" not in left and b"zanzibar" not in left


def test_deleting_an_import_that_filled_a_gap_keeps_the_message(wa, tmp_path):
    load(wa, instagram_zip(tmp_path / "bare.zip", THREADS))
    [filled] = load(wa, instagram_zip(tmp_path / "full.zip", THREADS, files=FILES))
    wa.remove(filled["id"])
    assert len(rows(wa)) == 8 and wa.media(spoken=False)[0]["state"] == "missing"


def test_upgrade_from_version_3(tmp_path):
    db = sqlite3.connect(tmp_path / "m.db")
    db.executescript("".join(MIGRATIONS[:3]) + """PRAGMA user_version=3;
        INSERT INTO task (id, created_at, updated_at, device_id, title) VALUES ('t','2026','2026','d','Keep me');
        INSERT INTO wa_chat VALUES ('c','Mei','2026');
        INSERT INTO wa_import (id, chat_id, source, started_at, status) VALUES ('i','c','x.zip','2026','done');
        INSERT INTO wa_message VALUES ('m','c','i',1,'2026-12-25T09:01:00','Mei','media','','k');
        INSERT INTO wa_media (id, chat_id, message_id, kind, state, link) VALUES ('a','c','m','voice','present','named'),
            ('b','c',NULL,'voice','present','none');""")
    db.close()
    store = Store(tmp_path / "m.db")
    assert SCHEMA_VERSION >= 4 and store.tasks()[0]["title"] == "Keep me"
    assert store.query("SELECT source, molly FROM wa_chat") == [{"source": "whatsapp", "molly": ""}]
    assert {r["import_id"] for r in store.query("SELECT import_id FROM wa_media")} == {"i"}
    store.close()


def test_a_large_archive_stays_out_of_memory(tmp_path):
    done = subprocess.run([sys.executable, str(Path(__file__).with_name("made_up.py")), str(tmp_path), "300"], capture_output=True, text=True, check=True)
    result = json.loads(done.stdout)
    assert result["zip_mb"] >= 300 and result["messages"] == 13_600 and result["skipped"] == 0
    assert result["skipping_growth_mb"] < 150 and result["copying_growth_mb"] < 150
