
import json
import logging
from datetime import datetime, timedelta

import numpy as np
import pytest

from molly import reference
from molly.assistant import Assistant
from molly.config import Config
from molly.control import StopControl
from molly.persona import MAX_WORDS, MODES, RULES, NotPermitted, Persona, TooLittle, mode_for
from molly.habits import Habits
from molly.store import Store
from molly.sync import export_changes
from molly.whatsapp import Transcript, WhatsApp
from molly.voice import clone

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


# The profile
def chat_of(days=6):
    """Mei is relaxed and repeats herself. Sam is not her."""
    lines, start = [], datetime(2026, 11, 1, 9)
    hers = ["heyy", "omg no worries at all", "u got this", "hahaha that is so funny 😂", "sounds good", "thank you so much ❤️", "im on the way", "good night"]
    for day in range(days):
        for i, text in enumerate(hers):
            lines.append((start + timedelta(days=day, minutes=i), "Mei", text))
        lines.append((start + timedelta(days=day, minutes=30), "Sam", "Dear colleague, I hereby confirm receipt of the attached document."))
    return "".join(f"{t:%d/%m/%Y, %H:%M} - {who}: {text}\n" for t, who, text in lines)


def learn(app):
    app.persona.permit(True)
    return app.persona.learn(app.control.token())


def test_nothing_is_learned_or_used_without_permission(app, tmp_path):
    add(app, tmp_path, chat_of())
    with pytest.raises(NotPermitted):
        app.persona.learn(app.control.token())
    assert app.persona.profile is None and app.persona.guidance("hi") == ""
    learn(app)
    assert app.persona.guidance("hi")
    app.persona.permit(False)
    assert app.persona.guidance("hi") == ""


def test_only_her_messages_count_and_a_few_are_not_enough(app, tmp_path):
    chat = add(app, tmp_path, chat_of(), molly="Mei")
    profile = learn(app)
    assert profile["basis"]["messages"] == 48 and "lower case" in profile["styles"]["casual"]["fields"]["writing"]["suggested"]
    app.persona.choose(chat, "Sam")
    with pytest.raises(TooLittle, match="Only 6"):
        learn(app)


def test_profile_maths():
    h = Habits({"Mei Lin"})
    for i, text in enumerate(["heyyy", "ok lah see you soon", "HAHAHA omg 😂😂", "Good night!", "thank you!!", "👩🏽\u200d💻 www.x.com"]):
        h.add(text, f"2026-01-0{i + 1}")
    h.add("A transcript. With Tidy Punctuation.", "2026-01-09", spoken=True)
    h.turn(1), h.turn(4)
    assert (h.messages, h.spoken, h.turns, h.bursts) == (6, 1, 2, 1)
    assert dict(h.emoji) == {"😂": 1, "👩🏽\u200d💻": 1} and dict(h.laughs) == {"haha": 1}
    assert dict(h.hellos) == {"hey": 1}
    assert dict(h.goodbyes) == {"good night": 1} and h.marks["lower"] == 3 and h.marks["excited"] == 2 and h.marks["warm"] == 1
    assert sorted(h.lengths.elements()) == [1, 2, 2, 2, 5]
    assert Habits(set()).describe()["work"]["emoji"] == ""


def test_expression_limits():
    h = Habits({"Mei Lin", "Sam"})
    def say(text, times, days):
        for i in range(times):
            h.add(text, f"2026-01-{i % days + 1:02}")
    say("can can", 5, 3), say("too rare", 4, 4), say("one day only", 9, 2), say("miss you meii", 9, 9), say("code 4821", 9, 9)
    say("see example.com", 9, 9), say("at Tuas Road", 9, 9), say("this one has five words", 9, 9), say("love Penang", 9, 9), say("sam's place", 9, 9)
    say("one step at a time", 9, 9)
    found = {e["text"] for e in h.expressions()}
    assert "one step at a" not in found and "step at a time" in found
    assert "can can" in found and all(1 <= len(e.split()) <= 4 for e in found)
    assert not [e for e in found for bad in ("rare", "only", "mei", "4821", "example", "road", "penang", "sam") if bad in e]


def test_offered_expressions_are_only_used_once_ticked(app, tmp_path):
    add(app, tmp_path, chat_of())
    offered = {e["text"] for e in learn(app)["basis"]["expressions"]}
    assert "sounds good" in offered and "sounds good" not in app.persona.text("casual")
    app.persona.tick("casual", "sounds good", True)
    assert "sounds good" in app.persona.guidance("hello") and "sounds good" not in app.persona.text("work")
    app.persona.tick("casual", "sounds good", False)
    assert "sounds good" not in app.persona.text("casual")


def test_edits_survive_learning_again_and_deleting_removes_all(app, tmp_path):
    add(app, tmp_path, chat_of())
    learn(app)
    p = app.persona
    p.edit("work", "tone", "Dry  and brief."), p.edit("casual", "emoji", ""), p.tick("work", "my own phrase", True), p.set_active(False)
    learn(app)
    assert "Tone: Dry and brief." in p.text("work") and "my own phrase" in p.text("work") and "No emoji" in p.text("casual")
    assert p.profile["styles"]["work"]["fields"]["tone"]["suggested"].startswith("Polite") and p.guidance("hi") == ""
    p.edit("work", "tone", None)
    assert "Polite" in p.text("work")
    p.delete()
    p.set_active(True)
    assert p.profile is None and p.text("work") == "" and not app.store.query("SELECT * FROM persona")


@pytest.mark.parametrize("request_, mode", [
    ("I'm so stuck", "motivation"), ("I can\u2019t start my report", "motivation"), ("feeling overwhelmed", "motivation"), ("I'm tired", "motivation"),
    ("draft an email to my professor", "work"), ("fix this code", "work"), ("notes for the client meeting", "work"), ("what's a good film", "casual")])
def test_style_follows_the_request(request_, mode):
    assert mode_for(request_) == mode


def test_guidance_is_short_and_always_keeps_the_rules(app, tmp_path):
    add(app, tmp_path, chat_of())
    learn(app)
    for mode in MODES:
        assert len(app.persona.text(mode).split()) <= MAX_WORDS and app.persona.text(mode).endswith(RULES)
    app.persona.edit("casual", "tone", "word " * 400)
    assert len(app.persona.text("casual").split()) == MAX_WORDS and app.persona.text("casual").endswith(RULES)
    assistant = Assistant(app.store, Config(), lambda *a: None)
    assert RULES in assistant._system("hello")["content"]


def test_no_message_ever_reaches_the_profile_guidance_logs_or_activity(app, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    said = []
    app.emit = lambda *a: said.append(a)
    once = "the zirconium vault opens with marmalade,my doctor Okonkwo said it is psoriasis,i kissed Bartholomew behind Vivocity"
    lines, start = [], datetime(2026, 11, 1, 20)
    for day in range(9):
        for text in ("locker 7731 again", "mail me at mei.secret@hush.example", "see https://hush.example/abc", "come to 14 Quillfeather Road", "ask Samwise first"):
            lines.append(f"{start + timedelta(days=day):%d/%m/%Y, %H:%M} - Mei: {text}\n")
    lines += [f"{start:%d/%m/%Y, %H:%M} - Mei: {text}\n" for text in once.split(",")]
    lines += [f"{start:%d/%m/%Y, %H:%M} - Mei: persimmon protocol\n"] * 12  # often, but on one day
    lines += [f"{start:%d/%m/%Y, %H:%M} - Samwise: the kumquat is mine\n"]
    add(app, tmp_path, chat_of() + "".join(lines), {"PTT-20261225-WA0001.opus": b"broken"})
    app._hear = lambda path, token: 1 / 0
    app.transcribe_pending(app.control.token())
    app.run(lambda token: (_ for _ in ()).throw(ValueError("zirconium")))
    while app.busy:
        pass
    learn(app)
    seen = json.dumps(app.store.query("SELECT * FROM persona"), ensure_ascii=False) + "".join(app.persona.text(m) for m in MODES)
    seen += app.persona.guidance("hi") + caplog.text + repr(said) + json.dumps(export_changes(app.store))
    for secret in ("zirconium", "marmalade", "okonkwo", "psoriasis", "bartholomew", "vivocity", "7731", "hush", "quillfeather", "samwise", "persimmon", "kumquat"):
        assert secret not in seen.lower(), secret


# The voice reference
def speech(seconds, rate=16_000, level=0.3, noise=0.0005):
    """Bursts of tone with pauses between them, standing in for someone talking."""
    t = np.arange(int(seconds * rate)) / rate
    sound = level * np.sin(2 * np.pi * 180 * t) * (t % 1 < 0.7)
    return (sound + np.random.default_rng(1).normal(0, noise, len(t))).astype(np.float32)


def test_the_best_clips_are_clean_and_the_right_length():
    good = reference.judge(speech(12))
    assert good["score"] == 100 and not good["problems"]
    for worse in (speech(6), speech(40), speech(12, level=0.01), np.clip(speech(12) * 9, -1, 1), speech(12, noise=0.05)):
        assert 0 <= reference.judge(worse)["score"] < 100 and reference.judge(worse)["problems"]
    assert reference.judge(speech(2))["score"] == reference.judge(np.zeros(16_000 * 10))["score"] == 0


def test_one_trimmed_clip_becomes_the_reference_only_with_permission(app, tmp_path, monkeypatch):
    monkeypatch.setenv("MOLLY_DATA", str(tmp_path))
    add(app, tmp_path, NOTE_CHAT, NOTES)
    monkeypatch.setattr(reference, "read_file", lambda path, rate, limit: speech(12, rate)[:int(limit * rate)])
    p, run = app.persona, lambda: reference.judge_all(app.persona, app.folder, app.control.token(), lambda *a: None)
    [note] = p.notes()
    with pytest.raises(NotPermitted):
        run()
    with pytest.raises(NotPermitted):
        reference.use(p, app.folder, note["id"], 1, 9, "hello")
    p.permit(True)
    run()
    assert [c["id"] for c in reference.candidates(p)] == [note["id"]] and not reference.unjudged(p)
    for start, end, words, id in ((0, 2, "x", note["id"]), (0, 9, " ", note["id"]), (0, 9, "x", p.notes(False)[0]["id"])):
        with pytest.raises(clone.RecordingError):
            reference.use(p, app.folder, id, start, end, words)
    reference.use(p, app.folder, note["id"], 1, 9, "Her exact words")
    saved = clone.saved_voice()
    assert saved["text"] == "Her exact words" and saved["source"] == "Molly's voice note from 25 Dec 2026" and reference.in_use()
    assert abs((clone.voice_dir() / "reference.wav").stat().st_size - 8 * 24_000 * 2) < 100
    p.permit(False)
    assert reference.candidates(p) == []


def test_instagram_mp4_audio_can_be_read(tmp_path):
    """The sample export's voice note is real audio in an .mp4, as Instagram stores it."""
    import zipfile
    from pathlib import Path
    with zipfile.ZipFile(Path(__file__).parent.parent / "samples" / "Instagram export (JSON).zip") as z:
        name = next(n for n in z.namelist() if n.endswith(".mp4"))
        (tmp_path / "a.mp4").write_bytes(z.read(name))
    assert reference.judge(reference.read_file(str(tmp_path / "a.mp4"), 16_000, 120))["seconds"] > 1
