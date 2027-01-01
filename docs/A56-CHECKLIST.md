# Galaxy A56 checklist

**Status: every check here is PENDING.** The owner says the phone is paired with the laptop, and no check below has been recorded as passed. Written on 2 January 2027 for phone app **build 65**.

**First finding on a real phone, 2 January 2027:** Google Play Protect blocked build 64 when it was opened from My Files ("App blocked to protect your device"). Build 64 asked for notification access. Build 65 doesn't. Whether Play Protect accepts build 65 is PENDING.

Write down what happened, not just yes or no. If something goes wrong, copy the exact words on the screen, or take a picture of it. Leave out private messages and callers' names.

## What the emulator showed

An emulator is a pretend phone on a computer. **None of this counts as a check on the A56.** PENDING in the tables below always means the real phone.

The emulator ran test builds on Android 16. Build 65 is made from the same app code as the last of them, but the build 65 file itself has not been run on an emulator.

| Part | Seen on the emulator | Never checked anywhere |
|---|---|---|
| A | Installing over the first version, with its task kept (A4, A5) | Samsung, Auto Blocker and Play Protect messages (A6) |
| B | Corrections, a reminder with the app closed, typed commands in aeroplane mode, Pause (B1, B3, B6) | Real speech, a whole night, the side button, smoothness (B2, B4, B7, B8, and speech in B5) |
| C | The microphone opening and closing, the "Hey Molly" switch staying off, music commands with a made-up player (C1, C2, C3, C4) | A real voice, Spotify (C5, C6) |
| D | A contact, an unknown number, answering by hand, a second call, vibrate, Do Not Disturb, and no names stored (D1, D3, D4, D6, D7, D11) | Loudness over a ringtone, a real locked phone, hidden numbers, WhatsApp, two SIMs, a long wait (D2, D5, D8, D9, D10) |
| E | Syncing with a test laptop app, a question waiting for the laptop, the model's speed (E1, E2, E4) | Real Wi-Fi, Tailscale, battery and heat (E3, E5) |
| F | One tap with and without Android's question, a cut download, Cancel, saying no (F1 to F4, F6) | Auto Blocker (F5) |
| G | With a test signal instead of a voice: Turn off, a restart, a removed permission, the camera, answer, decline and cancel (G4 to G7, G9 to G11, in part) | Hearing the phrase at all, battery, hours with the screen off, TV noise (G1, G2, G3, G8, G12) |
| H | Nothing | All of it |

The details are in [PROGRESS.md](PROGRESS.md) and [HANDS-FREE.md](HANDS-FREE.md#test-results).

## Before you start

- Laptop: Molly open, on your home Wi-Fi, not on a school or guest network.
- Phone: the same Wi-Fi, at least 30% battery and 1 GB free.
- Note these from the phone's **Settings > About phone > Software information**: Android version, One UI version.
- For part D you need someone who can ring you.

**Which build do I have?** Both versions call themselves 0.2. In Molly on the phone, open **Settings** (top right) and scroll down. If there is an **Incoming calls** section, you have build 65. If not, you have an older one. A green icon also means an older one, without the **Update** button.

## Part A: get build 65 (5 minutes)

This goes by hand one more time, because versions with the green icon can't update themselves. **Don't uninstall Molly first**, because that deletes her data on the phone.

| # | Do this | It should | Result |
|---|---|---|---|
| A1 | Note one task you can see in Molly on the phone | | PENDING |
| A2 | Delete the old `molly-phone.apk` from the phone. Copy the new one from the `updates` folder on the laptop | Be about 56 MB, with a new date | PENDING |
| A3 | Open it in **My Files**. If Android mentions unknown apps, allow it for My Files | Ask whether to update Molly, not show "App blocked" | PENDING |
| A4 | Tap **Update** | Install over the Molly you have | PENDING |
| A5 | Open Molly | Show the task from A1, your chats, the laptop as connected, and a blue and rose icon. **Settings** now has **Incoming calls** | PENDING |
| A6 | Write down any message from Samsung, Auto Blocker or Play Protect. If it is blocked again, press **Got it** and leave Play Protect on | There may be none | PENDING |

If Auto Blocker stops it, whether to change that setting is your decision.

No "Molly is updated" notification is expected this time. It comes with later updates.

## Part B: the basics (15 minutes)

| # | Do this | It should | Result |
|---|---|---|---|
| B1 | Type "add task test the phone tomorrow at 5pm", then "actually friday" | Move the one task, not add a second | PENDING |
| B2 | Tap the mic and say "what's on today" | Show your words, then answer. Android may first offer an English speech download | PENDING |
| B3 | Say "remind me in 5 minutes to stretch", then close Molly from the recent apps | Notify you on time | PENDING |
| B4 | Set a reminder for tomorrow morning and leave the phone alone overnight | Arrive on time | PENDING |
| B5 | Turn on aeroplane mode, tap the mic and say "list my tasks" | Answer, if the speech download is there | PENDING |
| B6 | Press **Pause** in Molly, then **Resume** | Do nothing while paused, then work again | PENDING |
| B7 | Set Molly as the digital assistant and the side button to match ([steps](ANDROID.md#the-side-button)). Hold the side button, unlocked and then locked | Open Molly's small panel and listen. Note what happens when locked | PENDING |
| B8 | Look at the ribbon and page changes for a minute | Move smoothly | PENDING |

## Part C: microphone and music (10 minutes)

| # | Do this | It should | Result |
|---|---|---|---|
| C1 | **Settings > Hands-free > Test the microphone for ten seconds**, and speak | Move the bar and name this phone | PENDING |
| C2 | Turn on **Listen for Hey Molly** | Say "This build of Molly doesn't contain the wake phrase listener", and stay off | PENDING |
| C3 | Start a song in Spotify. In Molly, type "pause the music", "play", "next song", "volume to 30 percent" | Do each one, and say what she could see | PENDING |
| C4 | Type "what's playing" | Say that something is playing, but that she can't see which song | PENDING |
| C5 | Type "play Blinding Lights by The Weeknd on Spotify", with Spotify closed, then paused, then playing | Play it. Note which Spotify plan you have and whether it was the right song | PENDING |
| C6 | Say the same with the mic, and from the side button | Play it, and finish her spoken reply | PENDING |

## Part D: calls (10 minutes, with a helper)

First turn on **Settings > Incoming calls > Say who is calling**, and choose which permissions to give. Ringer on, Do Not Disturb off, media volume up.

| # | Do this | It should | Result |
|---|---|---|---|
| D1 | A saved contact rings you | Say the name once. Note whether you can hear it over the ringtone | PENDING |
| D2 | The same with the phone locked | The same | PENDING |
| D3 | Answer by hand while she is speaking | Stop speaking, and the call goes on | PENDING |
| D4 | A number you haven't saved rings | Say "An unknown number is calling", never the digits | PENDING |
| D5 | Someone rings with their number hidden | Say "A private number is calling" | PENDING |
| D6 | Ring with the phone on vibrate, then with Do Not Disturb on | Stay silent both times | PENDING |
| D7 | A second call comes in while you are on a call | Stay silent | PENDING |
| D8 | A WhatsApp call comes in | Note what happens. She only knows about ordinary phone calls | PENDING |
| D9 | If you use two SIMs, ring each one | The same on both | PENDING |
| D10 | Ring after Molly has been closed for an hour | Still say who it is | PENDING |
| D11 | Open Activity in Molly | Show nothing about who called | PENDING |

Leave **Answer or decline by voice** off. It can't work until "Hey Molly" is in the app.

## Part E: with the laptop, and over time

| # | Do this | It should | Result |
|---|---|---|---|
| E1 | Add a task on each device | Cross within a few seconds | PENDING |
| E2 | Close Molly on the laptop. On the phone, ask "show my claude code sessions". Open the laptop's Molly again | Say it is waiting, then answer once | PENDING |
| E3 | Turn Wi-Fi off and Tailscale on, on both | Still sync | PENDING |
| E4 | Optional: download **Gemma 4 E2B** in Settings (about 2.5 GB, on Wi-Fi), then press **Test speed** | Give a result. Keep it | PENDING |
| E5 | Chat with that model on and off for ten minutes | Note the battery before and after, and whether the phone gets hot | PENDING |

## Part F: one-tap updates (waits for a build after 65)

These can't be done yet, because they need a newer build on the laptop.

| # | Do this | It should | Result |
|---|---|---|---|
| F1 | Tap **Update** once | Install, with or without a question. Note which. Molly closes, and a notification says "Molly is updated" | PENDING, needs a newer build |
| F2 | Turn Wi-Fi off halfway through the download, then on, then tap **Update** | Say the connection was lost, then carry on from there | PENDING, needs a newer build |
| F3 | Tap **Cancel** during a download | Keep working, and still offer **Update** | PENDING, needs a newer build |
| F4 | If Android asks, say no once | Say that nothing changed | PENDING, needs a newer build |
| F5 | If you normally keep Auto Blocker on, try with it on | Note whether it is stopped, and the words | PENDING, needs a newer build |
| F6 | If Android's window closes and nothing happens, wait 30 seconds, then press **Show it again** | Install. This happened once on the emulator, and the cause isn't known | PENDING, needs a newer build |

## Part G: "Hey Molly" (waits for the phrase listener)

Not possible yet. The listener needs two downloads, 58 MB in total, that haven't been approved.

| # | Do this | It should | Result |
|---|---|---|---|
| G1 | Say it 20 times from 1 m and 20 times from 3 m, in a quiet room and with a TV on | Count how often she heard you | PENDING, blocked |
| G2 | Leave it on for 8 hours without saying it. Do the same another day with it off | Compare battery, temperature and false wakes. Settings shows them | PENDING, blocked |
| G3 | Turn on **Also while the phone is locked**, and leave the screen off for 1, 4 and 8 hours | Still answer, with the notification still there | PENDING, blocked |
| G4 | Say it on a locked phone with that option off | Do nothing, with Android's green dot off | PENDING, blocked |
| G5 | Restart the phone, and later update Molly, with her as the digital assistant and without | Listen again by herself, or ask you to open her | PENDING, blocked |
| G6 | Take away the microphone permission while it is on, then open Molly | Say that she needs permission | PENDING, blocked |
| G7 | Press **Turn off** in the notification, while she listens and while she hears a request | Stop, and the green dot goes off | PENDING, blocked |
| G8 | Tap the mic while it is on | Hear the start of your sentence too | PENDING, blocked |
| G9 | Film with the camera, then use another voice recorder | Say she can't hear, then recover | PENDING, blocked |
| G10 | On test calls, say "Molly answer", "Molly decline" and "Molly cancel" | Say what she will do, wait three seconds, then do it, or stop | PENDING, blocked |
| G11 | Answer by hand soon after she says "Declining" | The call goes on. In the last moment she could still end it, so use a test call | PENDING, blocked |
| G12 | Play TV or music during a test call | Not answer or decline by herself | PENDING, blocked |

## Part H: the bike headset

H1 works now. The rest waits for the phrase listener.

| # | Do this | It should | Result |
|---|---|---|---|
| H1 | Connect it, choose it under **Microphone for hands-free**, and run the ten-second test. Cover the headset, then the phone | Name the headset, and the bar follows the headset | PENDING |
| H2 | Connect and disconnect it while she listens | Name the right microphone. Note how long it takes | PENDING, blocked |
| H3 | Play music on it with the automatic choice | Keep its sound quality, also between songs | PENDING, blocked |
| H4 | Stop the music | Go back to the headset after about ten seconds | PENDING, blocked |
| H5 | Turn hands-free off | Music sounds normal again | PENDING, blocked |
| H6 | Say "Hey Molly" and a request into the headset, with the phone in another room | Hear the request too. It may not, because the phone's speech service picks its own microphone | PENDING, blocked |
| H7 | Use it for an hour | Note the headset's own battery | PENDING, blocked |

Try the headset standing still first, never for the first time while riding.
