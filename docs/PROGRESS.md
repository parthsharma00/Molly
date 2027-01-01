# Progress

Where the work stands, for picking it up again. Updated 2 January 2027.

**Published:** version 0.2.0 on GitHub `main`, 2 January 2027, with phone app build 65 offered by the laptop. There is no GitHub release.

## Finished, and how each part was checked

| Part | Automated tests | Real Windows app | Android emulator | Real accounts or people |
|---|---|---|---|---|
| Chat, tasks, reminders, memory, corrections and follow-ups | Yes | Yes | Yes | |
| Claude Code: list, search, start, continue | Yes | Yes | Through Windows | One real session, on the Claude plan |
| Claude Code: carry on after a limit, finish notices, summaries, Claude.ai export | Yes | No | | No |
| eDimension and Google Calendar links | Yes | Yes, made-up calendars | Through Windows | No |
| School email, Google sign-in, moving events | Yes, stand-ins | No | | No |
| Briefing and evening review | Yes | Briefing | | |
| Meta ads and approvals | Yes | Yes, a stand-in for Meta | | No |
| Sales spreadsheet | Yes | No | | No |
| WhatsApp and Instagram imports, learned style | Yes | Yes, made-up chats | | No |
| Sync between Windows and phone | Yes | Yes | Yes | No real phone |
| New look, ribbon and guide | Yes | Pictures of every page, not a visible window | Yes | No real phone |
| Laptop updates | Yes | A throwaway copy updated and restarted itself | | Not from GitHub yet |
| Phone updates: the laptop's side | Yes | Its server handed the real build 64 to a stand-in phone on this computer, whole and with the right checksum | Fetched from a test laptop server | No real phone |
| Phone updates: installing with one tap | Yes | | Yes, details below | No real phone |
| Microphone, talk key, voices | Yes | Room noise only | Not tried | No |

The local model (qwen3:8b) is measured with `tests/evaluate_model.py`: 28 of 28 on the known requests (2 runs), and 12 of 12 on new wordings (1 run, after fixing what the first try of 9 of 12 showed).

### Phone updates with one tap

- The phone now hands a checked update to Android through an install session, so Android can skip its own question. If Android asks or blocks, Molly opens its window and says what to approve. Nothing installs without the tap on **Update**.
- A download that was cut off carries on where it stopped.
- The laptop refuses to offer an older build, or a different one with the same number. It never sends a piece of one build as part of another. It waits for the phone to finish reading before it replaces a build. Automated tests cover these, and a download cut partway and carried on with the right SHA-256.
- The first update from build 44 or older still uses the old way, so Android asks once more.
- Not known until a real phone is tried: whether Samsung skips the question, and what Auto Blocker does. The steps are in [the checklist](A56-CHECKLIST.md).

**Seen on the emulator** (Android 16, test builds, a test laptop app; 1 January 2027):

- One tap installed a same-key update with no question from Android, and the data stayed. This worked several times.
- With **Allow from this source** off, nothing was fetched, and **Open settings** opened the right page.
- When Android asked, its window opened. Approving, declining, leaving it and coming back were all handled. To make Android ask, its limit on silent updates was raised for the test.
- A cut download carried on from where it stopped. **Cancel** started again from zero.
- Refused, with the old app kept: another key, an older version, a damaged file, and a wrong checksum.
- The first update from an old build used the old way, with one more tap.

**Not explained:** once, approving in Android's window did nothing. Approving a second time worked, and it did not happen again.

**Not tested:** a real block by the phone (only simulated), real storage failures, Android 12 to 15, and any real phone.

### Hands-free on the phone

- Built: an opt-in listening service with a notification and **Turn off**, a microphone choice and meter, music commands, and saying who is calling. Unit tests cover the rules.
- Taken out in build 65: seeing which song is playing. It needed notification access, and Play Protect blocked build 64 on a real phone because of it.
- Not built: recognising "Hey Molly" itself. Voice answering of calls needs it too. The likely engine is sherpa-onnx, which is free and runs on the phone. Its English phrase model has no clear licence, so it must stay out of this public repository.
- What was checked, and what needs the A56 and a headset, is in [HANDS-FREE.md](HANDS-FREE.md) and [the checklist](A56-CHECKLIST.md).

## Next

1. **Live check on Windows** of push to talk, overlay, typed command box and custom voice, with no other copy of Molly running.
2. **Check with real accounts**, starting with eDimension's calendar link: how it marks assignments is an assumption.
3. **Website figures**, once the platform is known.
4. **Handing in assignments** when told to, with a receipt. No safe way in has been found yet.
5. **Release 2.0.0** when the table above has no gaps that matter. Until then this is a development version.

## Needs the owner

- A Galaxy A56, for [the checklist](A56-CHECKLIST.md). Every check on it is pending.
- Sign-ins: eDimension link, school email in Outlook (classic), Google Calendar, Meta ads.
- The website's platform, and the sales spreadsheet.
- Speaking a few test phrases in Settings > Microphone, and holding Fn in Find my key.
- Confirmation that the real Molly agrees, before her chats or voice are used.
