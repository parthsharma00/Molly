# Progress

Where the work stands, for picking it up again. Updated 27 December 2026.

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
| Phone updates | Yes | Yes | Fetched and installed from a test laptop app | No real phone |
| Microphone, talk key, voices | Yes | Room noise only | Not tried | No |

The local model (qwen3:8b) is measured with `tests/evaluate_model.py`: 28 of 28 on the known requests (2 runs), and 12 of 12 on new wordings (1 run, after fixing what the first try of 9 of 12 showed).

## Next

1. **Live check on Windows** of push to talk, overlay, typed command box and custom voice, with no other copy of Molly running.
2. **Check with real accounts**, starting with eDimension's calendar link: how it marks assignments is an assumption.
3. **Website figures**, once the platform is known.
4. **Handing in assignments** when told to, with a receipt. No safe way in has been found yet.
5. **Release 2.0.0** when the table above has no gaps that matter. Until then this is a development version.

## Needs the owner

- A Galaxy A56, for the checklist in [ANDROID.md](ANDROID.md).
- Sign-ins: eDimension link, school email in Outlook (classic), Google Calendar, Meta ads.
- The website's platform, and the sales spreadsheet.
- Speaking a few test phrases in Settings > Microphone, and holding Fn in Find my key.
- Confirmation that the real Molly agrees, before her chats or voice are used.
