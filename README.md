# Molly

A private personal assistant for Windows and Android. It runs on your own devices, costs nothing, and needs no API keys or accounts.

She keeps your tasks and reminders, talks and listens, follows school deadlines and your calendar, reports on your ads and sales, and works with Claude Code. The language model runs on your laptop. This is a development version: see [what has and hasn't been checked](docs/PROGRESS.md).

![Molly's start screen, with her ribbon and examples to try](docs/images/start.png)

Every picture here uses made-up data.

- **[Connect school, your calendar, ads and Claude Code](docs/CONNECT.md)**
- **[Install the phone app](docs/ANDROID.md)**, including what still needs checking on the real phone
- **[Connect the phone and the laptop](docs/SYNC.md)**, at home and away
- **[Music, calls and hands-free on the phone](docs/HANDS-FREE.md)**, still being built

## Start

Double-click `Molly.cmd`, or run:

```powershell
.\Molly.cmd
```

On a new computer, run `setup.cmd` first. It needs Python 3.11 or newer, and downloads about 1 GB of packages and speech models. Then install [Ollama](https://ollama.com) and run `ollama pull qwen3:8b`.

If something isn't working, this shows which parts are ready:

```powershell
.\.venv\Scripts\python.exe -m molly --check
```

The first time Molly opens she shows the **Guide** page: how to reach her, things to say with a **Try** button, and what you can connect.

Closing the window keeps Molly in the tray, so reminders and push to talk still work. To have her ready after every sign-in, tick **Settings > General > Start Molly when I sign in to Windows**. She then starts in the tray without opening the window.

### Tray menu

Right-click the Molly icon near the clock. It shows whether she is ready, listening, processing, speaking or paused, and offers Open Molly, Voice settings, Silent mode, Pause, Resume and Quit. Pause is the same as Stop in the window. Quit ends every Molly process and gives the graphics memory back. Ollama, a separate app, keeps running.

### The ribbon

The ribbon under Molly's name shows what she is doing. Rose means she is hearing you, blue means she is speaking, all the colours moving fast mean she is thinking, and a flat grey line means she is paused. Movement follows the Windows **Animation effects** setting, and **Settings > Overlay and shortcut** can turn it off.

### Updates

Molly looks for a new version on GitHub once a day. When there is one, **Update Molly** appears above Settings. It lists what's new, and nothing is installed until you press **Update and restart**. If the new version can't start on your computer, she goes back to the old one. You can check by hand, or turn the daily check off, in **Settings > General**. The phone app gets its updates from this laptop, normally with one tap on **Update** in the phone app: see [updates](docs/UPDATES.md).

## Use

| To | Do this |
|---|---|
| Type | Write in Chat and press Enter. Shift+Enter starts a new line |
| Talk | Hold Alt in any app, speak, then let go |
| Type from any app | Ctrl+Shift+Space, then Enter to send or Escape to close |
| Stop only this answer | Press Stop on the floating pill, or hold Alt to say something else |
| Stay quiet in class | Tray menu > Silent mode. Replies appear on the pill instead |
| Stop everything | Press Stop, press Ctrl+. in the window, use the tray menu, or say "stop" |
| Change page | Ctrl+1 to Ctrl+9 |
| Change model, voice, microphone, keys or overlay | Settings |

These commands never need the language model:

- "add task finish lab report by Friday 5pm", "list my tasks", "mark lab report as done"
- "remind me to call mum tomorrow at 7pm", "remind me every weekday at 9am to check email"
- "what's on today"
- "remember that my studio group meets on Tuesdays", "what do you remember"
- "search history for lab report", "search WhatsApp for deposit"

Type "help" for the full list. Anything else goes to the local model, which can use the same actions from ordinary sentences.

Molly remembers what the conversation is about. After "add task lab report by tomorrow", you can say "actually, Friday" or "I've finished it". She also puts common mishearings right, such as "cloud code" for Claude Code, and asks when she isn't sure.

### How Stop behaves

Stop cuts off speech, recording and the current reply, drops waiting requests, and holds reminders. Nothing starts until you press Resume, even after a restart. Dropped work does not come back; reminders that came due meanwhile fire on Resume. Your own clicks on the Tasks page still work while Molly is stopped.

### How Alt behaves

Hold to talk: the microphone opens after a 0.3 second hold and closes when you let go. A quick press, or Alt with another key such as Alt+Tab, works as usual. Pressing any key while talking cancels the recording. The microphone is off at all other times, except while you run a test in Settings.

If Alt clashes with another app, pick a different key in **Settings > Microphone**. F8 is recommended. F6 to F12, Right Ctrl, Caps Lock, Pause and Scroll Lock are also offered, with a note where a key has another use. A tap on Caps Lock or Scroll Lock still switches it; after talking, Molly switches it back. **Find my key** tries any key: press and hold it, and Molly shows what Windows received and whether holding and letting go can both be seen. Use it to find out whether Fn works on your laptop; many keyboards handle Fn themselves, and then Windows receives nothing.

### The floating pill

It appears while Molly listens, thinks and speaks, then hides. Click it to read the whole reply. It never takes the keyboard from the app you're using. Position, screen, visibility and animation are in **Settings > Overlay and shortcut**.

### If Molly can't hear you

Open **Settings > Microphone**. Choose a microphone, press **Show level** and speak. The bar is in decibels, and speech should reach the marked part (-45 dB or louder). A moving bar can still be too quiet. **Record 4 seconds and play back** shows the level and a verdict, plays the recording and shows what was recognised. **Test the talk key** checks the key, microphone and recognition together without sending anything.

Molly says which of these happened:

| Message | Meaning |
|---|---|
| Can't open, blocked, or stopped sending | No microphone, unplugged, blocked by Windows privacy settings, or held by another app |
| Sent only silence | Nothing above -80 dB arrived |
| Too quiet | There was sound, below -45 dB. Molly raises quiet speech before recognising it when it stands above the background |
| Didn't catch any words, or not sure | The sound was clear. Molly does not act on a doubtful result |

Molly records the signal before Windows' noise suppression where the microphone allows it, because that suppression can cut quiet or distant speech to silence. With no microphone chosen she follows the Windows default. If a chosen one is unplugged, she uses the default, says so, and goes back when it returns.

To report a problem, run this in the Molly folder, speak when asked, and paste the output. It prints levels and device names only, and saves no audio.

```
.venv\Scripts\python -m molly --check-mic
```

## School and calendar

The **School** page connects eDimension, school email, a timetable and Google Calendar. Each is off until you set it up, and [the guide](docs/CONNECT.md) explains how.

![Today](docs/images/today.png)

![The School page](docs/images/school.png)

- "What is due this week?", "Did any deadline change?", "What new assignments were added?"
- "What should I work on today?", "Which projects are unfinished?", "When am I free tomorrow?"
- "Add lunch with Sam to my calendar tomorrow at 1pm", "Plan a study session for physics"

Assignments become ordinary tasks and follow the deadline when it moves. A date that is only mentioned in an email is shown with the email's own words, and never becomes a task by itself. Every answer says when each source was last checked. If a check fails, Molly keeps the last good result and says so.

A morning briefing arrives at 8:00 and an evening review at 21:00. Nothing pops up between 22:30 and 7:30. The times are in `data/config.json`.

## Business

The **Business** page reads Meta ads and a sales spreadsheet.

![The Business page](docs/images/business.png)

- "How are my ads doing?", "Compare this week with last week", "Which of my ads is best?"
- "My sales last month", "Top products this week"

The figures are worked out by code, not by the language model. Recent days are marked as incomplete, because purchases can arrive days after a click, and Molly won't judge an ad on a handful of results. She only reads the spreadsheet and never writes to it.

**Changing ad spending always needs your approval.** It is off until you turn it on. Then "set the budget for Launch to 30" only makes a request, which shows the exact change on the Today page. If anything has changed by the time you approve, Molly does nothing and asks again.

## Claude Code

The **Claude** page lists and searches your Claude Code sessions, and can start new ones. Both are off until you turn them on.

- "Show my Claude Code sessions", "Which one was about the login problem?", "Summarise the second one"
- "Ask Claude Code to build a landing page", "Did it finish?", "Tell it to add tests"

Sessions use your Claude plan. Molly checks the sign-in first, removes API keys from the session's settings, and stops a session that would be billed any other way. If your plan's limit is reached, the work waits and carries on once after the reset. In a Git project Claude works in a separate copy; in a folder without Git it can only read.

## Phone

The **Phone** page connects the Android app. It is off until you tick it. Tasks, reminders, chats, memories and activity then stay the same on both devices, and each keeps working without the other. If you change the same thing on both, the page shows both versions and lets you choose. See [connecting the devices](docs/SYNC.md).

## Chats

Molly reads the files WhatsApp and Instagram themselves export. She does not connect to either or need your accounts.

1. In WhatsApp on your phone, open a chat, then **⋮ > More > Export chat > Include media**. Save it and move the ZIP to this laptop.
   For Instagram, export your information with Messages included, as HTML or JSON.
2. In Molly, open **Imported chats** and choose the ZIP, or the folder you extracted it to. An Instagram export holds every conversation, so tick the ones to import. Nothing from the others is kept.
3. Voice notes are turned into text on this laptop. You can keep using Molly meanwhile.

The page shows progress, missing attachments, transcripts, and messages that sound like a task or promise. Nothing becomes a task until you press **Add task**, and each suggestion links back to its message. Search covers messages and voice notes together.

- **Photos, videos and stickers are skipped** unless you tick the box to copy them.
- **Deleting removes everything.** Delete one import, or all of them, with files, transcripts and suggestions. Copies in `data/backups` stay until you delete them or they are replaced.
- **Importing again is safe.** Messages already here are skipped, so you can export the same chat every few weeks.
- **Uncertain matches are marked**, for example when the date order is unclear or a file isn't named in the chat.
- **Chats stay on this laptop.** They never sync to the phone and are never given to the language model. If you ask from the phone, it only hears how many matches there are.
- **Exports have limits.** WhatsApp caps how much one export holds, and leaves out media that was deleted from the phone.

To try it, import the made-up exports in `samples/`. The two WhatsApp ones overlap on purpose, and so do the two Instagram ones.

## Personality

Molly can write the way the person she is named after writes, if that person has agreed.

1. Import chats with her, then open **Personality**. Confirm that she has agreed, and pick which person she is in each chat.
2. Under **Voice notes**, decide about recordings whose sender is uncertain. Undecided ones are never used.
3. Under **Style**, press **Learn her style**. Edit any line, tick the expressions Molly may use, and read exactly what the language model is told. Casual chat, work and motivation each have their own version.

4. Under **Voice**, pick one clear voice note, trim it and correct its words. It becomes the recording for the [custom voice](#custom-voice). It must contain only her voice.

Molly counts habits, such as message length and punctuation, and keeps the numbers rather than the messages. She stays an AI assistant, never claims to be that person, and never mentions the chats. Learning again keeps your changes.

## Custom voice

Molly can speak in a voice copied from a recording. Only use a recording of someone who has agreed to it.

1. Run `.\setup-voice.cmd` once. It needs an NVIDIA graphics card and about 9 GB of disk space.
2. In **Settings > Voice**, tick that the person has agreed, then choose a recording. Use 10 to 15 seconds of one person talking clearly, with no music or noise.
3. Correct the written words if any are wrong, press **Preview voice**, then Save.

The recording is copied to `data/voice` and nothing is uploaded. Remove deletes that copy. To switch back, choose another voice in the same list.

The model loads when you first hold the talk key and unloads after 5 unused minutes. Until it is ready, or if it fails, Molly uses her ordinary voice.

### What was measured

On the RTX 5060 Laptop (8 GB), with a computer-generated stand-in recording:

| | Qwen3-TTS 0.6B (used) | Chatterbox Turbo |
|---|---|---|
| First sound of a sentence | 0.26 s, any length | 0.5 s short, 1.3 s medium, 3.7 to 4 s long |
| Speed against real time | 1.3 to 2 times | 1.6 to 3 times |
| Peak graphics memory | 3.8 GB, 2.4 GB of model once loaded | 3.7 GB |
| Closeness to the recording (1 is identical) | 0.90 to 0.93 | 0.84 to 0.87 |

Qwen was chosen because it sends sound while it is still generating, and its result was closer. Both models were tested on Windows with short, medium and long sentences.

In Molly, with qwen3:8b also loaded:

| | Ordinary voice | Custom voice |
|---|---|---|
| Question sent to first sound, middle of 7 | 1.2 s | 2.8 s |
| Range | 0.8 to 2.5 s | 2.7 to 4.3 s |
| Graphics memory in use | 6.2 GB | 7.7 GB of 8.2 GB |

Speech recognition adds roughly a second when you talk. Loading the custom voice takes 10 to 14 seconds, or about 35 the first time after installing. **The limit is memory, not speed:** the two models need slightly more than the card has, so Windows moves parts in and out, which costs about 1.6 seconds per answer. A game or video editor running at the same time will make it slower. A smaller language model would fix this.

## Architecture

```
Typed text ─────────────────────┐
Alt held → faster-whisper ──────┤
                                ▼
                       Command matcher ──(no match)──► Ollama, qwen3:8b
                                │                          │ tool calls
                                └──────────► Actions ◄─────┘
                                   stop check, approval rule, activity log
                                                │
        Scheduler (reminders) ─────────────► SQLite ◄──► phone server ◄──► Android app
                                                │
                              Window, tray notification, Piper voice
```

| File | Job |
|---|---|
| `molly/router.py`, `molly/when.py` | Match commands and read dates, with no model |
| `molly/llm.py` | Talk to Ollama. Cloud models are filtered out |
| `molly/tools.py` | Every action, and the single gate they pass through |
| `molly/control.py` | The stop control |
| `molly/assistant.py`, `molly/scheduler.py` | Run requests and reminders |
| `molly/store.py`, `molly/sync.py` | Database, and merging changes from both devices |
| `molly/link.py` | The phone server: pairing, encryption, syncing |
| `molly/whatsapp.py`, `molly/ui/connect.py` | Chat imports, and the Imported chats and Phone pages |
| `molly/exports.py`, `molly/instagram.py` | Open exports as streams, and read Instagram's HTML and JSON |
| `molly/persona.py`, `molly/habits.py`, `molly/reference.py`, `molly/ui/personality.py` | The learned writing style, its permission, and its page |
| `android/` | The phone app, in Kotlin and Jetpack Compose |
| `shared/` | The [sync format](docs/SYNC.md) and test cases both apps must pass |
| `molly/voice/` | Push to talk, microphone, speech recognition, spoken replies |
| `molly/voice/clone.py`, `clone_worker.py` | The custom voice, in its own process and `.venv-voice` |
| `molly/ui/` | The window, tray, settings and floating overlay |
| `molly/ui/presence.py`, `molly/ui/guide.py` | The ribbon and other movement; the guide and start screen |
| `molly/update.py` | Updates for this app, and handing new builds to the phone |
| `molly/startup.py`, `molly/launch.pyw` | Start with Windows |
| `molly/integrations.py` | Where outside services plug in, and what each can do right now |
| `molly/conversation.py`, `molly/names.py` | Follow-ups, corrections and misheard names |
| `molly/checks.py`, `molly/secrets.py` | Scheduled checks, notices and quiet hours; sign-ins in Windows Credential Manager |
| `molly/school.py`, `molly/ics.py`, `molly/mail.py`, `molly/google.py` | School answers, calendars, school email, Google Calendar |
| `molly/business.py`, `molly/meta_ads.py`, `molly/sheet.py` | Ads, sales, and approved spending changes |
| `molly/claude_code.py` | Claude Code sessions |

Your data is in `data/`: `molly.db`, `config.json`, logs, WhatsApp media in `whatsapp`, the phone server's key in `sync`, and one backup per day for the last seven days Molly was opened. None of it is encrypted, so anyone who can sign in to this Windows account can read it, including imported chats. Passwords, tokens and private calendar links are not in there: Windows Credential Manager holds them.

### Adding a service

Subclass `Integration` in `molly/integrations.py`, return `Tool` objects, and add it to the `Registry` in `molly/assistant.py`. The stop check, activity log and model access then apply automatically. Set `needs_approval=True`, with a `preview`, on anything that spends money: it waits for the user's click. For something to check on a schedule, add a `Source` from `molly/checks.py`.

### Settings only in `data/config.json`

`ollama_url`, `context_tokens`, `keep_alive` (how long the model stays in graphics memory), `preload_model`, `ptt_hold_ms`, `max_recording_s`, `speech_rate` (not used by the custom voice), `fallback_voice`, `custom_voice_idle_min`, `phone_port`, `quiet_from`, `quiet_to`, `briefing_at`, `review_at` (24-hour times, or empty for off), `claude_parallel`, `claude_timeout_min`, `claude_folder`. Quit Molly before editing the file.

## What came from Synergy

Molly is the successor to Synergy, whose code and history are kept in [`legacy/synergy-v1`](legacy/synergy-v1) and under the tag `synergy-v1.0.0`. Molly adapts these parts:

- Matching common commands locally before using a model
- The faster-whisper setup
- Silent mode and speech rate
- The plug-in shape of its agents

Left out: Synergy's wake word, Gemini, Google speech recognition (it sends audio online), and its Spotify and YouTube agents.

## Limitations

- **School, calendar and ads were tested with made-up services**, not with a real account.
- **Not available:** signing in to MyPortal or eDimension, handing in assignments, sending messages or email, live WhatsApp or Telegram, your website, web browsing, and controlling other apps.
- **Email times aren't trusted.** Only the day is used, because the sender may be in another time zone.
- **Ads: daily budgets, pausing and resuming only.** Lifetime budgets can't be changed.
- **The model is small.** qwen3:8b can misread a request or give wrong facts. Check Activity for what was really done.
- **A cold start is slow.** The first load after a restart took over a minute here. Molly loads the model at launch to hide this. It uses about 6 GB of graphics memory, for up to 30 minutes after the last use.
- **Reminders on Windows need Molly running.** Missed ones appear at the next launch. The phone app fires them even when it is closed.
- **You may be reminded twice** if the phone and laptop can't reach each other when a reminder is due.
- **A task's due time doesn't notify you.** Set a reminder as well.
- **English only**, including WhatsApp voice notes, and dates are read day first (3/1 is 3 January).
- **The microphone fix has not been tried with a real person's voice.** It was checked on room noise and synthetic speech. In heavy background noise, recognition can be confidently wrong. Laptop speakers played into the laptop's own microphone were too faint in earlier tries.
- **The custom voice has not been tried with a real person's recording yet.** It ignores the speech rate setting.
- **The overlay was only seen on one real screen**, at 125% scaling. A second screen was simulated. Full-screen games may cover it.
- **The talk key and shortcut can't be detected** while an app running as administrator is in front.
- **Task suggestions from WhatsApp go by wording alone**, so expect some misses and false alarms.
- **WhatsApp imports were tested with made-up exports** in the known iPhone and Android layouts, not with a real one.
- **Piper is GPL-licensed.** That is fine for personal use, but matters if you ever distribute Molly.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

```powershell
.\.venv\Scripts\python.exe -m pytest
```

The phone app has its own tests, described in [docs/ANDROID.md](docs/ANDROID.md).

## Licence

[MIT](LICENSE). See [what's in this version](docs/RELEASE-NOTES.md) and [what comes next](docs/PROGRESS.md).
