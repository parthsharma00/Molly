import json
import zipfile
from pathlib import Path

import pytest

from molly.control import StopControl, Stopped
from molly.store import Store
from molly.sync import export_changes
from molly.whatsapp import ImportProblem, Transcript, WhatsApp, find_tasks, parse

ANDROID = """25/12/2026, 09:00 - Messages and calls are end-to-end encrypted. Tap to learn more.
25/12/2026, 09:01 - Mei: Morning! Two lines
here: with a colon
25/12/2026, 09:02 - Mei: PTT-20261225-WA0001.opus (file attached)
25/12/2026, 09:03 - Sam: IMG-20261225-WA0002.jpg (file attached)
the caption
25/12/2026, 09:04 - Sam: ok
25/12/2026, 09:04 - Sam: ok
25/12/2026, 09:05 - Mei: Can you send me the lab data by Friday 5pm?
"""
MORE = ANDROID + "26/12/2026, 10:00 - Mei: Report.pdf (file attached)\n26/12/2026, 10:01 - Sam: Thanks\n"
FILES = {"PTT-20261225-WA0001.opus": b"voice", "IMG-20261225-WA0002.jpg": b"image"}


def make_zip(path: Path, text: str, files=FILES, name="WhatsApp Chat with Mei.txt") -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(name, text)
        for n, data in files.items():
            z.writestr(n, data)
    return path


@pytest.fixture
def wa(tmp_path):
    store = Store(tmp_path / "m.db")
    heard = {"voice": Transcript("I'll bring the soldering iron tomorrow.")}

    def hear(path, token):
        token.check()
        return 2.0, heard[path.read_bytes().decode()]
    app = WhatsApp(store, tmp_path / "media", StopControl(), lambda *a: None, hear)
    app.heard = heard
    yield app
    store.close()


def load(wa, path):
    token = wa.control.token()
    [result] = wa.import_export(path, token)
    wa.transcribe_pending(token)
    return result


def test_android_layout():
    messages, notes = parse(ANDROID)
    assert [m.kind for m in messages].count("system") == 1
    assert messages[1].text == "Morning! Two lines\nhere: with a colon"
    assert (messages[1].sender, messages[1].sent_at) == ("Mei", "2026-12-25T09:01:00")
    assert notes == []


def test_iphone_layout():
    text = ("[12/25/26, 2:03:11\u202fPM] Mei: \u200e<attached: 00000003-AUDIO-2026-12-25-14-03-11.opus>\n"
            "\u200e[12/25/26, 2:04:00\u202fPM] Sam: \u200eimage omitted\n[12/26/26, 12:05:00 AM] Sam: Hi\n")
    messages, _ = parse(text)
    assert [m.sent_at for m in messages] == ["2026-12-25T14:03:11", "2026-12-25T14:04:00", "2026-12-26T00:05:00"]
    assert (messages[1].kind, messages[1].media_kind) == ("media", "image")


def test_date_order_is_worked_out_or_flagged():
    def first(text):
        messages, notes = parse(text)
        return messages[0].sent_at[:10], bool(notes)
    assert first("1/2/26, 9:00 AM - A: x\n1/3/26, 9:00 AM - A: x\n2/1/26, 9:00 AM - A: x\n") == ("2026-01-02", False)
    assert first("1/2/2026, 09:00 - A: x\n") == ("2026-02-01", True)
    assert first("2026-02-01, 09:00 - A: x\n") == ("2026-02-01", False)


def test_import_links_media_and_transcribes(wa, tmp_path):
    result = load(wa, make_zip(tmp_path / "a.zip", ANDROID))
    assert (result["added"], result["duplicates"]) == (7, 0)
    [note] = wa.media(spoken=True)
    assert (note["sender"], note["sent_at"], note["transcript_status"]) == ("Mei", "2026-12-25T09:02:00", "done")
    [hit] = wa.search("soldering")
    assert hit["media_id"] == note["id"] and hit["sender"] == "Mei"
    assert wa.search("caption")[0]["sender"] == "Sam"
    assert wa.media(spoken=False) == []


def test_overlapping_exports_add_only_what_is_new(wa, tmp_path):
    load(wa, make_zip(tmp_path / "a.zip", ANDROID))
    again = load(wa, make_zip(tmp_path / "b.zip", ANDROID))
    assert (again["added"], again["duplicates"]) == (0, 7)
    more = load(wa, make_zip(tmp_path / "c.zip", MORE))
    assert (more["added"], more["duplicates"]) == (2, 7)
    assert len(wa.search("soldering")) == 1
    [missing] = wa.media(spoken=False)
    assert (missing["filename"], missing["state"]) == ("Report.pdf", "missing")
    load(wa, make_zip(tmp_path / "d.zip", MORE, {**FILES, "Report.pdf": b"pdf"}))
    assert wa.media(spoken=False) == []


def test_export_without_media_is_filled_in_later(wa, tmp_path):
    bare = ANDROID.replace("PTT-20261225-WA0001.opus (file attached)", "<Media omitted>").replace(
        "IMG-20261225-WA0002.jpg (file attached)", "<Media omitted>")
    load(wa, make_zip(tmp_path / "a.zip", bare, {}))
    assert [m["state"] for m in wa.media(spoken=False)] == ["omitted", "omitted"]
    result = load(wa, make_zip(tmp_path / "b.zip", ANDROID))
    assert result["added"] == 0
    assert len(wa.search("soldering")) == 1


def test_a_renamed_export_is_recognised(wa, tmp_path):
    load(wa, make_zip(tmp_path / "a.zip", ANDROID))
    result = load(wa, make_zip(tmp_path / "from phone.zip", ANDROID, name="_chat.txt"))
    assert result["added"] == 0
    assert "Recognised as" in result["note"]


def test_uncertain_and_unmatched_files_are_shown(wa, tmp_path):
    text = "25/12/2026, 09:01 - Mei: <Media omitted>\n26/12/2026, 09:01 - Mei: hi\n"
    load(wa, make_zip(tmp_path / "a.zip", text, {"PTT-20261225-WA0001.opus": b"voice", "odd.pdf": b"?"}))
    rows = {m["filename"]: m for m in wa.media(spoken=False)}
    assert rows["PTT-20261225-WA0001.opus"]["link"] == "guessed"
    assert rows["odd.pdf"]["link"] == "none" and rows["odd.pdf"]["sender"] is None


def test_two_files_for_one_gap_are_not_guessed(wa, tmp_path):
    files = {"PTT-20261225-WA0001.opus": b"voice", "PTT-20261225-WA0002.opus": b"other"}
    wa.heard["other"] = Transcript("")
    load(wa, make_zip(tmp_path / "a.zip", "25/12/2026, 09:01 - Mei: <Media omitted>\n", files))
    assert "guessed" not in [m["link"] for m in wa.media(spoken=False)]


def test_folder_import_and_hostile_names(wa, tmp_path):
    folder = tmp_path / "WhatsApp Chat - Mei"
    folder.mkdir()
    (folder / "_chat.txt").write_text(ANDROID, encoding="utf-8")
    assert load(wa, folder)["added"] == 7
    assert wa.imports()[0]["chat"] == "Mei"
    make_zip(tmp_path / "evil.zip", ANDROID, {"../../evil.txt": b"x", "C:\\evil.exe": b"x"})
    load(wa, tmp_path / "evil.zip")
    assert not list(tmp_path.rglob("evil.exe")) and not list(tmp_path.parent.glob("evil.txt"))


def test_unreadable_files_are_explained(wa, tmp_path):
    (tmp_path / "bad.zip").write_bytes(b"nope")
    make_zip(tmp_path / "empty.zip", "hello", {})
    for name in ("bad.zip", "empty.zip"):
        with pytest.raises(ImportProblem):
            wa.import_export(tmp_path / name, wa.control.token())
    assert [i["status"] for i in wa.imports()] == ["failed", "failed"]


def test_stop_halts_and_a_failed_note_can_be_retried(wa, tmp_path):
    token = wa.control.token()
    wa.control.stop()
    with pytest.raises(Stopped):
        wa.import_export(make_zip(tmp_path / "a.zip", ANDROID), token)
    assert wa.imports()[0]["status"] == "stopped" and not wa.start_import(tmp_path / "a.zip")
    wa.control.resume()
    good = wa.heard.pop("voice")
    load(wa, tmp_path / "a.zip")
    assert wa.counts()["failed"] == 1
    wa.heard["voice"] = good
    assert wa.start_transcribing(retry=True)
    while wa.busy:
        pass
    assert wa.counts()["failed"] == 0 and wa.search("soldering")


def test_suggestions_point_to_their_source(wa, tmp_path):
    load(wa, make_zip(tmp_path / "a.zip", ANDROID))
    found = {s["title"]: s for s in wa.suggestions()}
    assert set(found) == {"Send me the lab data", "Bring the soldering iron"}
    spoken = found["Bring the soldering iron"]
    assert (spoken["due"], spoken["kind"], spoken["sender"]) == ("2026-12-26", "promise", "Mei")
    task = wa.accept(spoken["id"])
    assert task["source"] == "whatsapp" and task["source_ref"].endswith(spoken["message_id"])
    wa.dismiss(found["Send me the lab data"]["id"])
    load(wa, make_zip(tmp_path / "b.zip", MORE))
    assert wa.suggestions() == []
    assert any(m["id"] == spoken["message_id"] for m in wa.message(spoken["message_id"]))


def test_ordinary_chat_is_not_a_task():
    for text in ("I'll be there", "see you tomorrow", "I will see", "can you believe it", "please stop"):
        assert find_tasks(text, "2026-12-25T09:00:00") == []


def test_chats_never_sync(wa, tmp_path):
    load(wa, make_zip(tmp_path / "a.zip", ANDROID))
    sent = json.dumps(export_changes(wa.store))
    assert "Mei" not in sent and "soldering" not in sent
