
import pytest

from molly.config import Config
from molly.control import StopControl
from molly.persona import Persona
from molly.store import Store
from molly.whatsapp import Transcript, WhatsApp

from test_whatsapp import make_zip

NOTES = {"PTT-20261225-WA0001.opus": b"hers", "PTT-20261225-WA0002.opus": b"his", "AUD-20261225-WA0003.mp3": b"song", "PTT-20261226-WA0009.opus": b"loose"}
NOTE_CHAT = ("25/12/2026, 09:01 - Mei: PTT-20261225-WA0001.opus (file attached)\n25/12/2026, 09:02 - Sam: PTT-20261225-WA0002.opus (file attached)\n"
             "25/12/2026, 09:03 - Mei: AUD-20261225-WA0003.mp3 (file attached)\n25/12/2026, 09:04 - Mei: hello\n")


@pytest.fixture
def app(tmp_path):
    store = Store(tmp_path / "m.db")
    app = WhatsApp(store, tmp_path / "media", StopControl(), lambda *a: None, lambda path, token: (9.0, Transcript(path.read_bytes().decode())))
    app.persona = Persona(store, Config())
    yield app
    store.close()


def add(app, tmp_path, text, files=None, molly="Mei"):
    [result] = app.import_export(make_zip(tmp_path / "c.zip", text, files or {}), app.control.token())
    app.persona.choose(result["chat_id"], molly)
    return result["chat_id"]


def test_permission_is_dated_and_can_be_withdrawn(app):
    assert not app.persona.permission
    app.persona.permit(True)
    assert app.persona.permission.startswith("20") and Persona(app.store, Config()).permission
    app.persona.permit(False)
    assert not app.persona.permission


def test_only_certain_voice_notes_are_hers_and_others_are_reviewed(app, tmp_path):
    chat = add(app, tmp_path, NOTE_CHAT, NOTES)
    p, names = app.persona, lambda certain: sorted(n["filename"] for n in app.persona.notes(certain))
    assert names(True) == ["PTT-20261225-WA0001.opus"]
    assert names(False) == ["AUD-20261225-WA0003.mp3", "PTT-20261226-WA0009.opus"]
    ids = {n["filename"]: n["id"] for n in p.notes(False)}
    p.decide(ids["PTT-20261226-WA0009.opus"], "molly"), p.decide(ids["AUD-20261225-WA0003.mp3"], "other")
    assert len(p.notes()) == 2 and not p.notes(False)
    p.decide(ids["AUD-20261225-WA0003.mp3"], "")
    assert len(p.notes(False)) == 1
    p.choose(chat, "")
    assert not p.notes() and not p.notes(False)
    with pytest.raises(ValueError):
        p.choose(chat, "Nobody")


def test_only_her_notes_are_transcribed_when_asked(app, tmp_path):
    add(app, tmp_path, NOTE_CHAT, NOTES)
    app.transcribe_pending(app.control.token(), app.persona.to_transcribe())
    assert [m["transcript"] for m in app.media(spoken=True) if m["transcript"]] == ["hers"] and not app.persona.to_transcribe()


def test_people_are_listed_for_each_chat(app, tmp_path):
    add(app, tmp_path, NOTE_CHAT)
    [chat] = app.persona.chats()
    assert (chat["molly"], [p["name"] for p in chat["people"]]) == ("Mei", ["Mei", "Sam"])
