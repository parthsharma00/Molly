# Progress

Where the work stands, for picking it up again. Updated 25 December 2026.

## Finished

- **Windows app:** chat, tasks, reminders, memory, voice, custom voice, tray, overlay, WhatsApp imports, phone sync.
- **Conversations:** corrections, follow-ups, pending questions, misheard names, honest service states.
- **Claude Code:** list and search sessions on this computer, start sessions on the Claude plan, continue, stop, and review them. One real session was started, finished and continued through Molly.
- **Android app:** all six milestone workflows, on the emulator only.

## In progress, each on its own local branch

| Branch | What | Merge order |
|---|---|---|
| `work/android` | Conversation fix on the phone, install guide | 1 |
| `work/voice` | Microphone causes and messages, Fn key test | 2 |
| `work/persona` | Instagram and WhatsApp imports, style profile, voice references | 3 |
| `work/base2` | Scheduled checks, quiet hours, sign-in storage, approvals. For school and business | 4, after persona |

`MIGRATIONS` in `molly/store.py` must list the persona entry before `DDL_CHECKS`. Never ship `work/base2` to a real database first.

## Next

1. **Claude Code extras:** short summaries by the local model, Claude.ai export search, waiting work that carries on after the plan limit resets, a notice when a long session finishes.
2. **School:** Outlook (classic) for school email, calendar links for eDimension, Google Calendar and timetables, "what is due" answers, morning briefing and evening review.
3. **Business:** Meta Ads by token or exported file, period comparison, creative review, read-only spreadsheet, spending approvals.
4. **Live check on Windows** of push to talk, overlay, typed command box and custom voice. The last run was disturbed by other heavy work.
5. **Publish:** privacy check, push `v2/molly`, pull request, rename the repository. Release only when the criteria are met.

## Needs the owner

- A Galaxy A56, for everything in the phone checklist.
- Sign-ins: school email, eDimension, MyPortal, Google Calendar, Meta Ads, and the website.
- Confirmation that the real Molly agrees, before her chats or voice are used.
