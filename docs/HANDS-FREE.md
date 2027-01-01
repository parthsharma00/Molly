# Hands-free: "Hey Molly", music and calls

Everything here is off until you turn it on. The mic button and the side button always work, with or without it.

**Not ready yet:** the part that recognises "Hey Molly" is not in the app. The switch says so and stays off. That also means answering calls by voice can't work yet. Saying who is calling, music commands, the microphone choice and the microphone test don't need it.

None of this has been tried on a real phone or headset. See [Test results](#test-results).

## Setup

### Hey Molly

1. Open Molly, then **Settings**, then **Hands-free**.
2. Under **Microphone for hands-free**, choose a microphone. Press **Test the microphone for ten seconds** and speak. The bar should move.
3. Turn on **Listen for Hey Molly**. Allow the microphone when Android asks.
4. In **Settings**, **Voice**, press **Choose the digital assistant app** and pick Molly. Without this, Molly can't open her panel from another app, and can't start listening again by herself after a restart.
5. Say "Hey Molly", wait for the beep, then speak.

To turn it off, press **Turn off** in the notification, or use the same switch in Settings.

If the phone is locked, Molly closes the microphone. **Also while the phone is locked** changes that. Anyone near the phone could then ask her things and hear the answers. On a locked phone she answers by voice and opens nothing.

### Music

Say or type "pause the music", "next song", "what's playing", "volume to 30 percent" or "play Blinding Lights on Spotify". There is no Spotify sign-in.

Play, pause, skip and volume work without extra access. To see which app and song is playing, Molly needs music access: **Settings**, **Music**, **Open notification access settings**. If Android says the setting is restricted, open Molly's App info, press the three dots, choose **Allow restricted settings**, and try again.

"Stop" alone still pauses Molly herself. "Pause" alone pauses the music only if Molly can tell that music is playing.

### Calls

In **Settings**, **Incoming calls**:

- **Say who is calling** works without Hey Molly.
- **Answer or decline by voice** needs Hey Molly to be on. Say "Molly answer" or "Molly decline" while the phone rings. She says "Answering" or "Declining" and waits three seconds. Say "Molly cancel" or use the phone's own buttons to stop her.

If Molly can't say "Answering" or "Declining" to the end, she does nothing and the phone keeps ringing. She also does nothing if hands-free goes off or another app takes the microphone during the three seconds, if the phone is on silent, vibrate or Do Not Disturb, if the media volume is at zero, or if you are already in a call.

## Permissions

| Permission | Why | When Android asks |
| --- | --- | --- |
| Microphone | To hear you | First use of the microphone |
| Notifications | To show that the microphone is on | When you first open Molly |
| Foreground service, microphone type | To keep listening when Molly isn't on screen | Never, it is built in |
| Change audio settings | To use a headset's microphone | Never, it is built in |
| Phone | To notice that the phone is ringing, and to answer or decline | When you turn on a call option |
| Call log | Android gives the caller's number only to apps with this. Molly doesn't read your past calls | When you turn on "Say who is calling". You can refuse |
| Contacts | To turn the number into a name | When you turn on "Say who is calling". You can refuse |
| Notification access | The only way Android lets an app see what is playing | You turn it on yourself in Android's settings |

Notification access is powerful. An app that has it can read and dismiss all notifications, including messages and sign-in codes. Molly's code ignores them, and asks Android not to send her any.

## Privacy

- Sound is checked on the phone a tenth of a second at a time and then dropped. It is not stored or sent.
- After "Hey Molly", your request goes to the phone's speech service, as when you press the mic. It stays on the phone unless you allowed the online service in Settings.
- Who called is not written to Activity, the chat or the log, and is not synced. The name is handed to the phone's speech engine to be spoken. Molly picks a voice stored on the phone when there is one.
- Music commands and replies are ordinary chat messages. Replies can contain song names, and your chats sync to your own paired laptop. Song names are not put in Activity or the log.

## What it can't do

- **It can't listen the low-power way.** Android keeps its hotword hardware for apps that come with the phone (the permission `MANAGE_HOTWORD_DETECTION`). So Molly keeps the microphone open, with a notification and Android's green dot. That uses battery.
- **It may not come back after a restart or an update.** It can only start by itself if Molly is the digital assistant app. Otherwise a notification asks you to open her.
- **Samsung may stop it** to save battery. If that happens, set Molly to **Unrestricted** under App info, **Battery**. Android doesn't restart it by itself.
- **A Bluetooth headset's microphone uses call mode.** Music on that headset stops or sounds like a phone call. The automatic choice therefore uses another microphone while music plays, and for ten seconds after.
- **Your request may use a different microphone.** The choice in Settings is for hearing "Hey Molly". After it, the phone's speech service picks its own, which may be the phone's.
- **One app at a time.** If another app takes the microphone, Android gives Molly silence. She says so and can't hear until it is free.
- **She doesn't listen during calls, while paused, or while she hears, answers or speaks.** You can't interrupt her with "Hey Molly".
- **She can be woken by mistake**, for example by a TV. Settings counts how often she woke and how often nobody spoke after.
- **She can't tell voices apart.** Anyone near the phone can say "Hey Molly", "Molly answer" or "Molly decline".
- **Songs:** what plays depends on your Spotify plan. Android doesn't let her open Spotify while she isn't on screen. If several apps play at once and none is Spotify, she changes nothing and says so.
- **Calls:** Android has no way to decline only a ringing call. If you answer by hand in the same instant that Molly declines, the call could end. She checks right before, so the gap should be a few milliseconds, but it isn't zero.
- **Two SIMs:** if a second number rings at the same time, she leaves both alone.

## Checks for the real phone and headset

Write down what happened, not just yes or no.

### Galaxy A56, before Hey Molly is in the app

1. Microphone test: does the bar move, and does it name the right microphone?
2. Music access: does the "Allow restricted settings" step work as described?
3. "Play X by Y on Spotify" with Spotify closed, paused and playing, with Molly on screen and from the side button. Which plan do you have, and did the right song play?
4. Pause, next, previous, volume, and "what's playing". Is the spoken reply cut off when Spotify opens?
5. Call from a contact, an unknown number and a hidden number. Can you hear the name over the ringtone? Try it locked too.
6. Call on each SIM. Call during another call. WhatsApp call.
7. Call after Molly has been closed for an hour. Does she still say who it is?

### Galaxy A56, once Hey Molly is in the app

1. Say it 20 times from 1 m and 20 times from 3 m, in a quiet room and with a TV on. Count how often she heard you.
2. Leave it on for 8 hours without saying it. Note false wakes, battery at the start and end, and temperature (Settings shows them). Do the same without it on another day and compare.
3. Leave the phone with its screen off for 1, 4 and 8 hours, with "Also while the phone is locked" on. Does she still answer? Is the notification still there?
4. Say it on a locked phone with that option off. Nothing should happen, and the green dot should be off.
5. Restart the phone, with Molly as the digital assistant app and without. Does listening come back, or does a notification ask you to open her?
6. Update Molly while it is on. Same question.
7. Take away the microphone permission while it is on, then open Molly.
8. Press Turn off while she listens, and while she hears a request. Does the green dot go off?
9. Press the mic button while it is on. Is the start of your sentence missing?
10. Use the camera to film, and another voice recorder, while it is on. Does she say she can't hear, and come back after?
11. "Molly answer", "Molly decline" and "Molly cancel" on test calls. Also answer by hand during the three seconds after "Declining", and check that the call goes on.

### Bluetooth headset

1. Test the microphone with the headset chosen. Does the bar follow the headset, and not the phone? Cover each in turn.
2. Connect and disconnect it while she listens. How long until Settings names the right microphone?
3. Play music on it with the automatic choice. Does the music keep its quality? Does it stay that way between songs?
4. Stop the music. Does she go back to the headset after about ten seconds?
5. Turn hands-free off. Does music sound normal again?
6. Say "Hey Molly" into the headset, then a request with the phone in another room. Did she hear the request?
7. Note the headset's own battery after an hour.

## Test results

**Unit tests on the computer:** the rules for listening, calls and music commands pass with a pretend phone, microphone and phrase listener. This says nothing about sound, battery or Android itself.

**EMULATOR RESULTS: TO FILL**

**GALAXY A56 RESULTS: TO FILL**

**HEADSET RESULTS: TO FILL**
