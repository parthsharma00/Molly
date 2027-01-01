# Molly on your Android phone

This guide is for someone who has never installed an app from a file. It is written for a Samsung Galaxy A56. Other phones with Android 12 or newer should also work.

## What the app does

- Keeps tasks, reminders, chats and things you ask it to remember.
- Understands follow-ups. "Add a task", then the details. "Actually, Friday". "Call it Physics lab report". "I've finished it".
- Fires reminders with the app closed and with no internet.
- Can run a small language model on the phone, if you download one.
- Can sync with Molly on your Windows computer, and hand it questions.
- Claude Code runs on Windows. The phone passes those requests to it. If Windows is away, the chat says it is waiting, and sends the request once.
- Can control music, and say who is calling, if you turn that on. See [hands-free](HANDS-FREE.md).

It has no accounts and uses no paid services. The phone does not read email, your calendar, eDimension, MyPortal or Meta Ads itself. When it is paired, it passes those questions to Molly on Windows, which answers from what is [connected there](CONNECT.md). Telegram is not built yet, and Molly says so.

## Install it

You only do this once. After that, [updates arrive from your laptop](UPDATES.md), and normally need one tap on **Update** in Molly.

For those updates, the app has two Android permissions:

- **Install unknown apps**. Android shows it as **Allow from this source**. It is off until you turn it on for Molly, and you can turn it off again.
- **Update apps without asking again** (`UPDATE_PACKAGES_WITHOUT_USER_ACTION`). It lets Android skip its own question after you press **Update**. Android may still ask.

Molly only uses them to update herself.

The file you need is `app-arm64-v8a-release.apk`. On the computer that builds Molly it is in `android\app\build\outputs\apk\release`. The `x86_64` file is for emulators only.

### Way 1: copy the file to the phone

1. Copy the APK to the phone. Use a USB cable (choose **File transfer** on the phone), or a private link that only you can open.
2. On the phone, open **My Files** and tap the APK.
3. Android asks you to let that app install unknown apps. Allow it for this install. Then tap **Install**.
4. Afterwards, you can switch the permission off again: **Settings > Apps > My Files > Install unknown apps**.

Samsung's **Auto Blocker** may stop the install. It is under **Settings > Security and privacy > Auto Blocker**. It protects the phone, so turning it off is your decision. If you do turn it off, turn it back on after installing. It may also stop an update from your laptop. Molly then tells you, and leaves the setting to you.

Google **Play Protect** may also check the app. Build 64 was blocked on a real phone with "App blocked to protect your device", because it asked for notification access. Build 65 no longer does. If a later build is blocked, press **Got it**, leave Play Protect on, and report the words on the screen.

### Way 2: install over USB with adb

Use this if Way 1 does not work, or for updates from the computer.

1. Download **SDK Platform-Tools** from Google's Android developer site and unzip it.
2. On the phone, open **Settings > About phone > Software information** and tap **Build number** seven times.
3. Open **Settings > Developer options** and turn on **USB debugging**. Auto Blocker can block this too.
4. Connect the cable. Tap **Allow** on the phone when it asks about this computer.

Open PowerShell in the `platform-tools` folder. Check that the phone is listed:

```powershell
.\adb.exe devices
```

Then install. Use the full path to the APK:

```powershell
.\adb.exe install -r "C:\path\to\app-arm64-v8a-release.apk"
```

`-r` keeps your data when you update. Turn **USB debugging** off when you are done.

An update only installs over an app that was signed with the same key. This project signs with the build computer's own debug key. An APK built on another computer will be refused. Do not uninstall to fix that without syncing first, because uninstalling deletes the phone's data and models.

## First run

1. Open Molly.
2. Allow notifications. Without them, reminders cannot show.
3. Type "help" to see what works with no model.
4. Try "add task finish lab report by Friday 5pm".

The first time you press the microphone, allow it.

## The side button

Menu names can differ between One UI versions.

1. **Settings > Apps > Choose default apps > Digital assistant app**, then choose **Molly**. The button in Molly's settings, **Choose the digital assistant app**, opens a related screen.
2. **Settings > Advanced features > Side button > Long press > Digital assistant**.

Now a long press opens Molly's small panel and starts listening. Listening for "Hey Molly" is separate, off by default and not ready yet: see [hands-free](HANDS-FREE.md).

If this does not work, use the ordinary Molly app icon and press the microphone. Everything else is the same.

## Offline speech

Molly recognises speech on the phone. It needs Android's offline English speech pack. If the pack is missing, Molly says so and asks Android to download it. You may also find it under your phone's voice input or speech settings.

If the phone has no offline recognition at all, you can allow the online speech service in Molly's settings. What you say is then sent to its provider.

## Download a model (optional)

Open Molly's settings, then **Language model on this phone**. Press **Download** and keep Molly open. Use Wi-Fi.

| Model | Download | Use it for |
|---|---|---|
| Gemma 4 E2B | about 2.5 GB | The default. Best answers, and it can add tasks and reminders |
| Qwen3 1.7B | about 1 GB | Slower than Gemma and less reliable |
| Qwen3 0.6B | about 0.6 GB | Chat only. It never used a tool in testing |

These were measured on an **emulator** on a fast laptop, **not on a phone**. A phone will differ.

| Model | Load | First words | Speed | Memory used | Result |
|---|---|---|---|---|---|
| Gemma 4 E2B | 7.3 s | 0.8 s | 10.9 tokens a second | 1435 MB | 6 of 6 everyday requests handled, including a task and a reminder |
| Qwen3 1.7B | 13.7 s | 5.0 s | 4.3 tokens a second | 2310 MB | 2 of the first 4 handled, and one false claim that Molly caught |
| Qwen3 0.6B | not recorded | not recorded | not recorded | not recorded | Never used a tool |

A model can only delete or cancel something if your own words ask for it. If it says it did something and no tool did it, Molly says so.

## Connect to Windows

Follow [SYNC.md](SYNC.md). It covers pairing at home and using Tailscale away from home.

## What works with no internet

| Works on the phone alone | Needs Windows | Needs internet |
|---|---|---|
| Commands, follow-ups, tasks, reminders | Claude Code | Downloading a model, once |
| Memory and history search | Searching imported WhatsApp chats | The online speech service, only if you allow it |
| Chat with a downloaded model | | |
| Speech, if the offline pack is there | | |

Syncing needs the two devices to reach each other, on home Wi-Fi or Tailscale.

## Build it yourself

You need a JDK (17 or newer) and the Android SDK with platform 37.2. The Gradle wrapper downloads Gradle 9.9.4 and checks it.

Tell Gradle where the SDK is:

```powershell
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
```

Go to the app's folder:

```powershell
cd android
```

Run the tests and build:

```powershell
.\gradlew.bat testDebugUnitTest assembleRelease
```

The shared tests in `shared/` hold the Windows app's answers, and the phone must match them. After changing the Windows parsing, regenerate them from the project folder:

```powershell
.\.venv\Scripts\python.exe shared\make_conversation_cases.py
```

Do not run `connectedDebugAndroidTest` on a phone or emulator you care about. It uninstalls the app when it finishes, which deletes its data and models.

## What has been checked, and what has not

### Checked on the emulator only

These are **emulator** results. None of them is a phone result.

- The on-device tests (36) passed. The unit tests (91) also pass, and run on the computer.
- In aeroplane mode: "Add a task", then the details, "Actually, Friday", "call it Physics lab report" and "I've finished it" all changed one task.
- With the phone not paired, the reported Claude conversation got three different, honest answers.
- A question Molly had asked was still waiting after the app was force stopped and opened again.
- A reminder fired on time after Android killed the app in the background. To test this, Molly was first unset as the digital assistant, because Android keeps the assistant app running.
- Stop and Pause ended a Gemma reply while it was being written. The half-written text is not kept.
- "Answer on phone" answered a waiting question. A Claude Code question does not offer it.
- With the Gemma model, "I need to post the parcel on Monday, keep track of it" added a task.

Updates through Android's install sessions:

- One tap installed an update without a question, and the data stayed.
- Android's own question, a refusal, a lost connection, Cancel, another key, an older version and a damaged file were all handled. The details are in [PROGRESS.md](PROGRESS.md).

### Never checked on a real phone

- Anything on a Galaxy A56. The owner says it is paired, but no check on it has been recorded.
- Speech input with real speech. The only thing tested is the message for a missing offline pack.
- Speed, memory, heat and battery.
- The side button.
- Reminders after hours of battery saving.
- Sync over real Wi-Fi or Tailscale.
- Updates from the laptop: whether Samsung skips the question, asks, or blocks the update, and what Auto Blocker does.

## Checklist for your A56

The steps are in one place now: [the Galaxy A56 checklist](A56-CHECKLIST.md). It also shows what was only seen on the emulator. Every check on the phone is still pending.
