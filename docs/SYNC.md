# Sync, version 1

How the Windows and Android apps share tasks, reminders, chats, memories and activity. Windows runs a small server ([molly/link.py](../molly/link.py)) and does the merging ([molly/sync.py](../molly/sync.py)). The phone connects to it ([Link.kt](../android/app/src/main/java/app/molly/Link.kt), [Store.kt](../android/app/src/main/java/app/molly/Store.kt)). There is no cloud service or account in between.

## Connect the devices

### At home

1. On Windows, open **Phone** and tick **Let my phone connect to this computer**. If Windows Firewall asks, allow **private networks** only.
2. Make sure Windows treats your Wi-Fi as private: **Settings > Network & internet > Wi-Fi > your network > Private network**.
3. Press **Pair a phone** and scan the code with the phone's camera. Molly opens and asks before it connects. If the camera doesn't open Molly, press **Copy pairing link** on Windows, get the link to your phone, and paste it into the phone app's **Settings**.

The code works once, for five minutes. After that the phone finds Windows by itself whenever both are on the same network. School and guest Wi-Fi often block devices from reaching each other. Use the next section there.

### Away from home

Use [Tailscale](https://tailscale.com), a private network between your own devices. Its personal plan is free. This laptop already has it.

1. Install Tailscale on the phone and sign in with the same account as the laptop.
2. Turn it on. If you paired while Tailscale was running on Windows, there is nothing else to do: the phone already has that address. If not, pair again.

The laptop must be awake, online and running Molly. If it isn't, the phone keeps working and catches up later. Never forward port 47821 on your router. Molly refuses connections from public internet addresses.

## What happens when

| Situation | Result |
|---|---|
| Both on, phone app open | A change usually reaches the other device within a second or so |
| Phone app closed | Android syncs after a change, when a network returns, and about every 15 minutes. Battery saving can delay this |
| Windows off or unreachable | The phone says so. Tasks, reminders, memory and search carry on, and changes are stored |
| A question needs Windows | The chat shows "Waiting for Windows" until it answers. You can cancel it, or answer it on the phone if a model is installed |
| Different fields changed on each device | Both changes are kept |
| The same field changed on both | The newer edit is used. The other is saved under "Changed on both devices", where you can switch to it |
| One device edits what the other deleted | The edit wins and the item comes back |
| Molly is paused on one device | Pause applies to that device. Pausing the phone also cancels the questions it sent to Windows |

"Newer" depends on both clocks being right, so leave automatic time on.

**Work never runs twice.** Windows marks a question as claimed in its database before it starts, and never restarts a claimed one. If Molly closes partway, the question shows as failed and you choose whether to send it again.

**Reminders** fire on the phone first. If a paired phone was in touch in the last 24 hours, Windows waits 20 seconds for it to report the reminder as done. If the devices can't reach each other at that moment, both will remind you.

Settings, the pause state, voice recordings, models and **imported WhatsApp chats never sync**. A task you accept from a chat does, like any other task.

## Format

The full field list is in [shared/sync-v1.schema.json](../shared/sync-v1.schema.json). Validate against it on both sides.

## Envelope

```json
{
  "format": "molly.sync", "version": 1,
  "device_id": "windows-1a2b3c4d",
  "cursor": 42, "has_more": false,
  "records": [{
    "entity": "task", "id": "<uuid>",
    "created_at": "2026-12-25T05:00:00.000Z", "updated_at": "2026-12-25T05:00:00.000Z",
    "deleted_at": null, "device_id": "windows-1a2b3c4d",
    "data": {"title": "Finish lab report", "notes": "", "status": "open",
             "due": "2026-12-28T09:00:00.000Z", "completed_at": null,
             "source": "voice", "source_ref": null, "source_time": "2026-12-25T05:00:00.000Z"}
  }]
}
```

Entities: `task`, `reminder`, `conversation`, `message`, `memory`, `activity`, `job`, `conflict`.

- `job` is a request the phone leaves for Windows. Its status goes `waiting`, `running`, then `done`, `failed` or `cancelled`, and never backwards.
- `conflict` keeps the value that was not used, so it can be restored.
- `base`, sent only by the phone, is the record as both devices last agreed on it, or null if Windows has never had it. Windows compares both sides with it to see who changed what.

`job`, `conflict` and `base` were added in milestone 3. The version is still 1 because older records remain valid. A record without a `base` key is handled the old way: the newer whole record wins.

## Rules

1. **IDs** are UUIDs made on the device that creates the record.
2. **Timestamps** are UTC with exactly three decimals, so comparing them as text gives time order.
3. **Due values** on tasks are null, a plain `YYYY-MM-DD` (that day wherever you are), or an exact UTC timestamp. Reminders always use a timestamp.
4. **Deletes** set `deleted_at`. Rows are kept so the deletion reaches the other device.
5. **Every edit** must set `updated_at` later than the value it replaces, even if the device clock is behind.
6. **Windows merges** field by field against `base`. `status` and `completed_at` move together, as do a reminder's `due_at`, `repeat`, `status` and `fired_at`. Finishing the same thing on both devices is not a conflict.
7. **The phone** sends its changes, then takes Windows' version of each record as it is, unless that record has changed on the phone since it was sent. Those go in the next round.
8. **Cursors**: each side remembers the last change it sent and received. Repeat while `has_more` is true. Receiving the same records twice is harmless.
9. **All or nothing**: apply each envelope in one transaction, and save the cursors in the same one.

## Connection

HTTPS on port 47821, off until you turn it on. Every request is a POST with JSON.

| Path | Purpose |
|---|---|
| `/pair` | Swap the one-time code for a token. Five wrong tries cancel the code |
| `/status` | Is Windows there, is it paused, which model is ready |
| `/sync` | Send changes and receive changes |
| `/app` | One piece of a newer phone app, checked against the SHA-256 that `/status` gave |
| `/wait` | Answers when Windows has something new, or after 25 seconds |

- **Encryption.** Windows makes its own certificate. The pairing code carries its fingerprint, and the phone accepts that certificate and no other.
- **Access.** Each phone has its own random token, and Windows stores only a hash of it. **Remove** on the Phone page cuts a phone off at once.
- **Reach.** Only home-network, Tailscale and local addresses are answered.

## Checks

`tests/test_link.py` covers merging, pairing and claiming work, with a stand-in phone. `CoreTest.kt` covers the phone's rules on Android. `shared/command-cases.json` holds Windows' answers for dates and commands, and the Android tests must match them. After changing the Windows parser, regenerate it with `python shared/make_cases.py`.
