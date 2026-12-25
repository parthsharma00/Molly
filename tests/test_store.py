import json
from pathlib import Path

import jsonschema
import pytest

from molly.store import Store
from molly.sync import apply_changes, export_changes


@pytest.fixture
def pair(tmp_path):
    a, b = Store(tmp_path / "a.db"), Store(tmp_path / "b.db")
    yield a, b
    a.close(), b.close()


def test_persists_and_searches(tmp_path):
    store = Store(tmp_path / "m.db")
    chat = store.create("conversation", title="t")
    store.create("message", conversation_id=chat["id"], role="user", text="Thermodynamics lecture notes")
    store.create("task", title="Buy milk", source="chat")
    store.close()
    store = Store(tmp_path / "m.db")
    assert store.tasks()[0]["title"] == "Buy milk"
    assert len(store.search_messages("thermo lect")) == 1
    assert store.search_messages('"; DROP') == []
    assert store.search_messages("***") == []
    store.close()


def test_failed_write_rolls_back(tmp_path):
    store = Store(tmp_path / "m.db")
    with pytest.raises(RuntimeError), store.transaction():
        store.create("task", title="x")
        raise RuntimeError
    assert store.tasks() == []
    store.close()


def test_sync_matches_schema_and_converges(pair):
    a, b = pair
    task = a.create("task", title="Original")
    a.create("reminder", text="r", due_at="2026-12-26T09:00:00.000Z")
    chat = a.create("conversation", title="c")
    a.create("message", conversation_id=chat["id"], role="user", text="searchable words")
    a.create("memory", text="m")
    a.log("task", "s")
    envelope = json.loads(json.dumps(export_changes(a)))
    schema = json.loads((Path(__file__).parent.parent / "shared/sync-v1.schema.json").read_text())
    jsonschema.validate(envelope, schema)
    assert apply_changes(b, envelope) == 6
    assert apply_changes(b, envelope) == 0  # repeat delivery is harmless
    assert len(b.search_messages("searchable")) == 1

    a.update("task", task["id"], title="From A")
    b.update("task", task["id"], title="From B")
    b.delete("task", task["id"])
    to_b, to_a = export_changes(a, envelope["cursor"]), export_changes(b)
    apply_changes(a, to_a)
    apply_changes(b, to_b)
    assert a.get("task", task["id"]) == b.get("task", task["id"])


def test_sync_pages_and_rejects_bad_input(pair):
    a, b = pair
    for i in range(5):
        a.create("task", title=str(i))
    cursor, total = 0, 0
    while True:
        page = export_changes(a, cursor, limit=2)
        total += apply_changes(b, page)
        cursor = page["cursor"]
        if not page["has_more"]:
            break
    assert total == 5
    with pytest.raises(ValueError):
        apply_changes(b, {"format": "molly.sync", "version": 99, "records": []})


def test_backup_keeps_recent(tmp_path):
    store = Store(tmp_path / "m.db")
    store.create("task", title="saved")
    folder = tmp_path / "backups"
    folder.mkdir()
    for day in range(1, 10):
        (folder / f"molly-2020-01-0{day}.db").touch()
    target = store.backup(folder)
    assert store.backup(folder) is None
    assert len(list(folder.glob("*.db"))) == 7
    copy = Store(target)
    assert copy.tasks()[0]["title"] == "saved"
    copy.close(), store.close()
