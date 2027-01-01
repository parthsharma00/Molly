"""Phone sync: merging, pairing, and running work at most once. A Python stand-in plays the phone."""
import base64
import hashlib
import http.client
import json
import random
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import jsonschema
import pytest

from molly import store as store_module
from molly.assistant import Assistant
from molly.config import Config
from molly.link import Link, _allowed
from molly.scheduler import Scheduler
from molly.control import StopControl
from molly.store import DDL, ENTITIES, Store, iso
from molly.update import PIECE
from molly.sync import apply_changes, export_changes, resolve_conflict

SCHEMA = json.loads((Path(__file__).parent.parent / "shared/sync-v1.schema.json").read_text(encoding="utf-8"))


class Phone:
    """Follows the phone's rules from docs/SYNC.md."""

    def __init__(self, folder):
        self.store = Store(folder / "phone.db")
        self.store.device_id = "android-test"
        self.pulled = self.pushed = 0
        self.agreed = {}

    def outgoing(self):
        envelope = export_changes(self.store, self.pushed)
        for r in envelope["records"]:
            r["base"] = self.agreed.get(r["id"])
        jsonschema.validate(envelope, SCHEMA)
        return envelope

    def take(self, envelope, sent):
        jsonschema.validate(envelope, SCHEMA)
        self.pushed = sent["cursor"]
        self.agreed |= {r["id"]: {**r["data"], "deleted_at": r["deleted_at"]} for r in sent["records"]}
        dirty = {c["entity_id"] for c in self.store.query("SELECT * FROM changes WHERE seq>?", (self.pushed,))}
        for r in envelope["records"]:
            if r["id"] in dirty:
                continue
            with self.store.transaction():
                seq = self.store.last_seq()
                self.store.db.execute(f"DELETE FROM {r['entity']} WHERE id=?", (r["id"],))
                apply_changes(self.store, {**envelope, "records": [r]})
                self.store.db.execute("DELETE FROM changes WHERE seq>?", (seq,))
            self.agreed[r["id"]] = {**r["data"], "deleted_at": r["deleted_at"]}
        self.pulled = envelope["cursor"]

    def sync(self, windows):
        sent = self.outgoing()
        apply_changes(windows, sent)
        self.take(export_changes(windows, self.pulled), sent)


@pytest.fixture
def pair(tmp_path):
    windows, phone = Store(tmp_path / "w.db"), Phone(tmp_path)
    yield windows, phone
    windows.close(), phone.store.close()


def same(windows, phone, entity, id):
    keys = (*ENTITIES[entity], "deleted_at")
    a, b = windows.get(entity, id), phone.store.get(entity, id)
    assert {k: a[k] for k in keys} == {k: b[k] for k in keys}
    return a


def test_offline_edits_to_different_fields_are_both_kept(pair):
    windows, phone = pair
    task = phone.store.create("task", title="Lab report")
    phone.sync(windows)
    windows.set_task_done(task["id"], True)
    phone.store.update("task", task["id"], notes="Ask Mei for the data")
    phone.sync(windows)
    merged = same(windows, phone, "task", task["id"])
    assert (merged["status"], merged["notes"]) == ("done", "Ask Mei for the data")
    assert windows.conflicts() == []


@pytest.mark.parametrize("phone_last", [True, False])
def test_same_field_conflict_is_kept_and_can_be_switched(pair, phone_last):
    windows, phone = pair
    task = windows.create("task", title="Old")
    phone.sync(windows)
    edits = [lambda: windows.update("task", task["id"], title="From Windows"),
             lambda: phone.store.update("task", task["id"], title="From phone")]
    for edit in edits if phone_last else edits[::-1]:
        edit()
        time.sleep(0.003)
    phone.sync(windows)
    kept, other = ("From phone", "From Windows") if phone_last else ("From Windows", "From phone")
    assert same(windows, phone, "task", task["id"])["title"] == kept
    [conflict] = windows.conflicts()
    assert json.loads(conflict["fields"]) == {"title": {"kept": kept, "other": other}}
    assert phone.store.conflicts()[0]["id"] == conflict["id"]
    resolve_conflict(windows, conflict["id"], use_other=True)
    phone.sync(windows)
    assert same(windows, phone, "task", task["id"])["title"] == other
    assert windows.conflicts() == phone.store.conflicts() == []


def test_deleting_does_not_lose_an_edit(pair):
    windows, phone = pair
    task = windows.create("task", title="Keep me")
    gone = windows.create("task", title="Delete me")
    phone.sync(windows)
    windows.delete("task", task["id"])
    phone.store.update("task", task["id"], title="Edited")
    phone.store.delete("task", gone["id"])
    phone.sync(windows)
    assert same(windows, phone, "task", task["id"])["deleted_at"] is None
    assert same(windows, phone, "task", gone["id"])["deleted_at"]
    assert len(windows.conflicts()) == 1


def test_a_lost_answer_is_harmless(pair):
    windows, phone = pair
    task = windows.create("task", title="Old")
    phone.sync(windows)
    windows.update("task", task["id"], title="W")
    phone.store.update("task", task["id"], title="P")
    apply_changes(windows, phone.outgoing())  # the answer never arrives
    windows.update("task", task["id"], notes="later")
    for _ in range(2):
        phone.sync(windows)
    assert same(windows, phone, "task", task["id"])["notes"] == "later"
    assert len(windows.conflicts()) == 1


def test_editing_on_the_phone_during_a_sync_is_not_overwritten(pair):
    windows, phone = pair
    task = windows.create("task", title="Old")
    phone.sync(windows)
    phone.store.update("task", task["id"], notes="one")
    windows.update("task", task["id"], title="New")
    sent = phone.outgoing()
    apply_changes(windows, sent)
    phone.store.update("task", task["id"], notes="two")  # while waiting for the answer
    phone.take(export_changes(windows, phone.pulled), sent)
    assert phone.store.get("task", task["id"])["notes"] == "two"
    phone.sync(windows)
    done = same(windows, phone, "task", task["id"])
    assert done["notes"] == "two"
    assert done["title"] == "New"


def test_both_devices_reminding_is_not_a_conflict(pair):
    windows, phone = pair
    r = windows.create("reminder", text="Call", due_at="2026-01-01T09:00:00.000Z")
    phone.sync(windows)
    windows.update("reminder", r["id"], status="fired", fired_at="2026-01-01T09:00:00.100Z")
    phone.store.update("reminder", r["id"], status="fired", fired_at="2026-01-01T09:00:00.900Z")
    phone.sync(windows)
    assert same(windows, phone, "reminder", r["id"])["fired_at"].endswith("900Z")
    assert windows.conflicts() == []


def test_jobs_never_move_backwards(pair):
    windows, phone = pair
    job = phone.store.create("job", request="x", conversation_id="c", message_id="m")
    phone.sync(windows)
    assert windows.claim_job(job["id"]) and not windows.claim_job(job["id"])
    windows.finish_job(job["id"], "done", "answer")
    phone.store.update("job", job["id"], status="cancelled")  # too late
    phone.sync(windows)
    assert same(windows, phone, "job", job["id"])["status"] == "done"


def test_upgrade_keeps_data_and_a_copy(tmp_path):
    import sqlite3
    db = sqlite3.connect(tmp_path / "m.db")
    db.executescript(f"BEGIN;{DDL}PRAGMA user_version=1;COMMIT;")
    db.execute("INSERT INTO task (id,created_at,updated_at,device_id,title) VALUES ('t','2026','2026','windows-1','Old task')")
    db.commit(), db.close()
    store = Store(tmp_path / "m.db")
    assert store.tasks()[0]["title"] == "Old task"
    assert store.waiting_jobs() == []
    store.close()
    copy = sqlite3.connect(tmp_path / "backups" / f"before-schema-{store_module.SCHEMA_VERSION}.db")
    assert copy.execute("PRAGMA user_version").fetchone()[0] == 1
    copy.close()


# Over the network
class Model:
    def __init__(self):
        self.seen, self.gate = [], threading.Event()
        self.gate.set()

    def chat(self, messages, tools, token, on_text):
        self.seen.append(messages[-1]["content"])
        while not self.gate.wait(0.02):
            token.check()
        on_text("An answer.")
        return {"role": "assistant", "content": "An answer."}

    def check(self): ...


@pytest.fixture
def server(tmp_path):
    store = Store(tmp_path / "w.db")
    model = Model()
    assistant = Assistant(store, Config(), lambda *a: None, llm=model)
    link = Link(store, tmp_path / "sync", lambda name, data: name == "synced" and assistant.start_remote_jobs())
    link.start(0, "127.0.0.1")
    yield store, assistant, link, model
    link.stop(), assistant.close(), store.close()


def call(link, path, body, token="", fingerprint=None):
    context = ssl._create_unverified_context()
    conn = http.client.HTTPSConnection("127.0.0.1", link.port, context=context, timeout=30)
    conn.connect()
    seen = hashlib.sha256(conn.sock.getpeercert(True)).hexdigest()
    assert seen == (fingerprint or link.fingerprint)
    conn.request("POST", path, json.dumps(body), {"Authorization": f"Bearer {token}"})
    response = conn.getresponse()
    answer = json.loads(response.read())
    conn.close()
    return response.status, answer


def pair_phone(link):
    code = parse_qs(urlsplit(link.pairing_link()).query)
    status, answer = call(link, "/pair", {"secret": code["s"][0], "device_id": "android-test", "name": "Phone"},
                          fingerprint=code["f"][0])
    assert status == 200
    return answer["token"], code["s"][0]


def test_pairing_is_required_and_works_once(server):
    store, _, link, _ = server
    empty = {"since": 0, "changes": export_changes(store, 10**9)}
    assert call(link, "/sync", empty)[0] == 401
    assert call(link, "/pair", {"secret": "", "device_id": "x", "name": "x"})[0] == 403
    token, secret = pair_phone(link)
    assert call(link, "/pair", {"secret": secret, "device_id": "x", "name": "x"})[0] == 403
    assert call(link, "/status", {}, token)[0] == 200
    assert call(link, "/sync", {"since": 0}, token)[0] == 400
    assert token not in str(store.query("SELECT * FROM peer"))
    link.unpair("android-test")
    assert call(link, "/status", {}, token)[0] == 401


def test_wrong_codes_close_pairing(server):
    link = server[2]
    secret = parse_qs(urlsplit(link.pairing_link()).query)["s"][0]
    for _ in range(5):
        assert call(link, "/pair", {"secret": "guess", "device_id": "x", "name": "x"})[0] == 403
    assert call(link, "/pair", {"secret": secret, "device_id": "x", "name": "x"})[0] == 403


def test_only_private_networks():
    assert _allowed("192.168.1.4") and _allowed("100.101.1.2") and _allowed("127.0.0.1")
    assert not _allowed("8.8.8.8") and not _allowed("100.1.1.1")


def test_wait_answers_when_something_changes(server):
    store, _, link, _ = server
    token, _ = pair_phone(link)
    since = store.last_seq()
    threading.Timer(0.3, lambda: store.create("task", title="x")).start()
    start = time.monotonic()
    assert call(link, "/wait", {"since": since}, token)[1]["changed"]
    assert time.monotonic() - start < 3


def until(check, seconds=5):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end
        time.sleep(0.02)


def send_job(phone, link, token, text):
    chat = phone.store.create("conversation", title="t")
    m = phone.store.create("message", conversation_id=chat["id"], role="user", text=text, source="typed")
    job = phone.store.create("job", request=text, conversation_id=chat["id"], message_id=m["id"])
    sent = phone.outgoing()
    for _ in range(2):  # delivered twice
        status, answer = call(link, "/sync", {"since": phone.pulled, "changes": sent}, token)
        assert status == 200
    phone.take(answer["changes"], sent)
    return job["id"], chat["id"]


def test_phone_work_runs_once_and_the_answer_returns(server, tmp_path):
    store, assistant, link, model = server
    phone = Phone(tmp_path)
    token, _ = pair_phone(link)
    assistant.start()
    id, chat = send_job(phone, link, token, "Explain entropy")
    until(lambda: store.get("job", id)["status"] == "done")
    assert model.seen == ["Explain entropy"]
    phone.sync(store)
    assert phone.store.get("job", id)["result"] == "An answer."
    assert [m["role"] for m in phone.store.messages(chat)] == ["user", "assistant"]
    phone.store.close()


def test_phone_work_waits_while_windows_is_stopped(server, tmp_path):
    store, assistant, link, model = server
    phone = Phone(tmp_path)
    token, _ = pair_phone(link)
    assistant.start()
    assistant.control.stop()
    id, _ = send_job(phone, link, token, "Explain entropy")
    time.sleep(0.3)
    assert store.get("job", id)["status"] == "waiting" and model.seen == []
    assistant.control.resume()
    until(lambda: store.get("job", id)["status"] == "done")
    model.gate.clear()
    id, _ = send_job(phone, link, token, "Explain heat")
    until(lambda: store.get("job", id)["status"] == "running")
    assistant.control.stop()
    until(lambda: store.get("job", id)["status"] == "failed")
    phone.store.close()


def test_interrupted_work_is_never_repeated(server):
    store, assistant, _, model = server
    job = store.create("job", request="x", conversation_id=assistant.conversation_id, message_id="m")
    store.claim_job(job["id"])  # and then Windows lost power
    assistant.start()
    until(lambda: store.get("job", job["id"])["status"] == "failed")
    assert model.seen == []


def test_the_phone_reminds_first(tmp_path):
    store, fired = Store(tmp_path / "m.db"), []
    now = datetime.now(timezone.utc)
    store.create("reminder", text="new", due_at=iso(now - timedelta(seconds=5)))
    store.create("reminder", text="old", due_at=iso(now - timedelta(seconds=60)))
    scheduler = Scheduler(store, StopControl(), lambda r, late: fired.append(r["text"]), lambda: True)
    scheduler.tick()
    assert fired == ["old"]
    scheduler.leave_to_phone = lambda: False
    scheduler.tick()
    assert fired == ["old", "new"]
    store.close()


def test_shared_command_cases_are_current(monkeypatch, tmp_path):
    """The Android app is tested against this file, so it must match what Windows does now."""
    import runpy
    path = Path(__file__).parent.parent / "shared/make_cases.py"
    saved = path.with_name("command-cases.json").read_text(encoding="utf-8")
    module = runpy.run_path(str(path))
    monkeypatch.setattr(Path, "write_text", lambda self, text, **_: tmp_path.joinpath("x").write_bytes(text.encode()))
    module["main"]()
    assert json.loads(tmp_path.joinpath("x").read_bytes()) == json.loads(saved)


def test_only_a_paired_phone_can_fetch_the_phone_app(server):
    _, _, link, _ = server
    folder = link.app.folder
    folder.mkdir(parents=True)
    (folder / "molly-phone.apk").write_bytes(b"app")
    (folder / "molly-phone.json").write_text(json.dumps({"code": 9, "version": "0.2", "size": 3, "sha256": "ab"}))
    assert call(link, "/app", {"sha256": "ab", "offset": 0})[0] == 401
    token, _ = pair_phone(link)
    assert call(link, "/status", {}, token)[1]["app"]["code"] == 9
    assert call(link, "/app", {"sha256": "ab", "offset": 0}, token) == (200, {"data": "YXBw"})
    assert call(link, "/app", {"sha256": "old", "offset": 0}, token)[0] == 410
    for offset in (-1, 3, "x"):
        assert call(link, "/app", {"sha256": "ab", "offset": offset}, token)[0] == 400
    (folder / "molly-phone.apk").unlink()
    assert call(link, "/app", {"sha256": "ab", "offset": 0}, token)[0] == 410
    assert call(link, "/status", {}, token)[1]["app"] is None


def test_a_download_cut_partway_carries_on(server, tmp_path):
    _, _, link, _ = server
    data, token = random.Random(1).randbytes(2 * PIECE + 1000), pair_phone(link)[0]
    sha256, folder, got = hashlib.sha256(data).hexdigest(), link.app.folder, tmp_path / "got.apk"
    folder.mkdir(parents=True)
    (folder / "molly-phone.apk").write_bytes(data)
    (folder / "molly-phone.json").write_text(json.dumps({"code": 9, "version": "0.2", "size": len(data), "sha256": sha256}))

    def fetch(offset):
        status, answer = call(link, "/app", {"sha256": sha256, "offset": offset}, token)
        assert status == 200
        return base64.b64decode(answer["data"])

    got.write_bytes(fetch(0))
    conn = http.client.HTTPSConnection("127.0.0.1", link.port, context=ssl._create_unverified_context(), timeout=30)
    conn.request("POST", "/app", json.dumps({"sha256": sha256, "offset": PIECE}), {"Authorization": f"Bearer {token}"})
    assert len(conn.getresponse().read(1000)) == 1000
    conn.sock.close()  # the connection drops in the middle of the second piece
    conn.close()
    link.stop()  # and Molly is closed and opened again
    link.start(0, "127.0.0.1")
    with open(got, "ab") as file:
        while file.tell() < len(data):
            file.write(fetch(file.tell()))
    assert hashlib.sha256(got.read_bytes()).hexdigest() == sha256
    assert data[12345:12345 + PIECE] == fetch(12345)  # any place will do
