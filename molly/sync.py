"""Shared data format and merging for device sync (docs/SYNC.md, shared/sync-v1.schema.json).

Windows is where edits from both devices meet, so the merge happens here. A phone
record carries `base`, the version both devices last agreed on. Comparing each side
with it shows who changed what: edits to different fields are both kept, and only
two different edits to the same field become a conflict, which is recorded for the
user instead of being lost. The phone then takes the merged result.
"""
from __future__ import annotations

import json
from typing import Any

from .store import COMMON, ENTITIES, Store

FORMAT, VERSION = "molly.sync", 1
# Fields that only make sense together, so they are merged as one.
GROUPS = {"task": [("status", "completed_at")],
          "reminder": [("due_at", "repeat", "status", "fired_at")]}
REPORTED = {"task": "title", "reminder": "text", "memory": "text"}  # entity -> the field that names it
JOB_ORDER = {"waiting": 0, "running": 1, "cancelled": 2, "failed": 3, "done": 3}


def export_changes(store: Store, since: int = 0, limit: int = 500) -> dict[str, Any]:
    """Records changed after cursor `since`. Repeat with the returned cursor while has_more."""
    with store.lock:
        rows = store.query("SELECT * FROM changes WHERE seq>? ORDER BY seq LIMIT ?", (since, limit + 1))
        has_more, rows = len(rows) > limit, rows[:limit]
        records = []
        # A record changed several times is sent once, in its current state.
        for entity, id in dict.fromkeys((r["entity"], r["entity_id"]) for r in rows):
            row = store.get(entity, id)
            records.append({"entity": entity, **{k: row[k] for k in COMMON},
                            "data": {k: row[k] for k in ENTITIES[entity]}})
    return {"format": FORMAT, "version": VERSION, "device_id": store.device_id,
            "cursor": rows[-1]["seq"] if rows else since, "has_more": has_more, "records": records}


def apply_changes(store: Store, envelope: dict[str, Any]) -> int:
    """Merge an envelope from another device in one transaction. Returns records changed here."""
    if envelope.get("format") != FORMAT or envelope.get("version") != VERSION:
        raise ValueError("Unsupported sync format or version")
    applied = 0
    with store.transaction():
        for record in envelope["records"]:
            entity = record["entity"]
            if entity not in ENTITIES or set(record["data"]) != set(ENTITIES[entity]):
                raise ValueError(f"Malformed {entity!r} record")
            applied += _apply(store, entity, record)
    return applied


def _apply(store: Store, entity: str, record: dict[str, Any]) -> bool:
    current = store.get(entity, record["id"])
    if current is None:
        _put(store, entity, record)
        return True
    ours, theirs = (current["updated_at"], current["device_id"]), (record["updated_at"], record["device_id"])
    if ours == theirs:
        return False
    if "base" not in record:  # no common version to compare with: the newest edit wins
        if ours > theirs:
            return False
        _put(store, entity, record)
        return True

    seen = store.query("SELECT 1 FROM received WHERE record_id=? AND updated_at=? AND device_id=?",
                       (record["id"], *theirs))
    if seen:  # sent again because our answer was lost: just send the result again
        store._changed(entity, record["id"])
        return False
    store.db.execute("INSERT OR REPLACE INTO received VALUES (?,?,?)", (record["id"], *theirs))
    mine = {k: current[k] for k in (*ENTITIES[entity], "deleted_at")}
    other = {**record["data"], "deleted_at": record["deleted_at"]}
    merged, lost = merge(entity, record["base"], mine, other, theirs > ours)
    if merged == other and theirs > ours:
        _put(store, entity, record)
    elif merged == mine:
        store._changed(entity, record["id"])  # the phone needs our version
    else:
        store._write(entity, record["id"], merged)
    if lost and entity in REPORTED:
        _record_conflict(store, entity, record, merged, lost, theirs > ours)
    return merged != mine


def _put(store: Store, entity: str, record: dict[str, Any]) -> None:
    row = {**{k: record[k] for k in COMMON}, **record["data"]}
    updates = ",".join(f"{k}=excluded.{k}" for k in row if k != "id")
    store.db.execute(
        f"INSERT INTO {entity} ({','.join(row)}) VALUES ({','.join('?' * len(row))}) "
        f"ON CONFLICT(id) DO UPDATE SET {updates}", list(row.values()))
    store._changed(entity, row["id"])


def merge(entity: str, base: dict[str, Any] | None, ours: dict[str, Any], theirs: dict[str, Any],
          theirs_newer: bool) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Combine two versions of one record. Returns (result, {field: {kept, other}} for lost edits)."""
    if entity == "job":  # progress only moves forward, so finished work can't become waiting again
        a, b = JOB_ORDER[ours["status"]], JOB_ORDER[theirs["status"]]
        return dict(theirs if b > a else ours), {}
    base = base or {}
    changed = {f for f in ours if f not in base or base[f] != ours[f]}
    changed_there = {f for f in theirs if f not in base or base[f] != theirs[f]}
    result, lost = dict(ours), {}
    grouped = GROUPS.get(entity, [])
    singles = [(f,) for f in ENTITIES[entity] if not any(f in g for g in grouped)]
    for group in [*grouped, *singles]:
        if not changed_there & set(group):
            continue
        pick = {f: theirs[f] for f in group}
        if not changed & set(group):
            result |= pick
            continue
        # Both devices reminding, or both ticking a task off, is agreement: only the moment differs.
        if all(ours[f] == theirs[f] for f in group if f not in ("fired_at", "completed_at")):
            result |= {f: max(filter(None, (ours[f], theirs[f])), default=None) if f in ("fired_at", "completed_at")
                       else ours[f] for f in group}
            continue
        mine = {f: ours[f] for f in group}
        kept, other = (pick, mine) if theirs_newer else (mine, pick)
        result |= kept
        lost |= {f: {"kept": kept[f], "other": other[f]} for f in group if kept[f] != other[f]}
    # A deletion never throws away an edit made on the other device.
    result["deleted_at"] = ours["deleted_at"]
    if bool(ours["deleted_at"]) != bool(theirs["deleted_at"]):
        deleted, deleter, editor = ((ours["deleted_at"], changed, changed_there) if ours["deleted_at"]
                                    else (theirs["deleted_at"], changed_there, changed))
        if "deleted_at" not in deleter:  # the other device restored it
            result["deleted_at"] = None
        elif editor - {"deleted_at"}:
            result["deleted_at"] = None
            lost["deleted_at"] = {"kept": None, "other": deleted}
        else:
            result["deleted_at"] = deleted
    return result, lost


def _record_conflict(store: Store, entity: str, record: dict[str, Any], merged: dict[str, Any],
                     lost: dict[str, dict[str, Any]], theirs_kept: bool) -> None:
    here, there = store.device_id, record["device_id"]
    store.create("conflict", record_entity=entity, record_id=record["id"],
                 label=merged[REPORTED[entity]], fields=json.dumps(lost, ensure_ascii=False),
                 kept_device=there if theirs_kept else here, other_device=here if theirs_kept else there,
                 status="open")


def resolve_conflict(store: Store, id: str, use_other: bool) -> None:
    """Close a conflict, first switching the record to the edit that lost if asked."""
    with store.transaction():
        conflict = store.get("conflict", id)
        if use_other:
            values = {field: pair["other"] for field, pair in json.loads(conflict["fields"]).items()}
            store._write(conflict["record_entity"], conflict["record_id"], values)
        store.update("conflict", id, status="resolved")
