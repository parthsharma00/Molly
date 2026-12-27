# Updates

Nothing is ever installed until you press the button.

## Laptop

When a new version is on GitHub, **Update Molly** appears above Settings. Press it, read what's new, then choose **Update and restart**. Your tasks, chats and settings are not touched.

Molly only moves forward along the published history, and stops if her own files were changed on this computer. She starts the new version in the background first. If that fails, she goes back to the one you have.

## Phone

The phone gets its updates from your laptop, over the same encrypted connection it uses to sync. Nothing is downloaded from a store or website.

1. Keep Molly open on both devices.
2. On the phone, press **Update** in the bar at the top.
3. The first time, Android asks you to let Molly install apps. Tap **Settings**, turn on **Allow from this source**, go back, and press **Update** again.
4. Android asks "Do you want to update this app?" Tap **Update**.

The phone checks that the file arrived whole, and Android refuses anything not signed with the same key as the app you have. Samsung's **Auto Blocker** can stop the install: see [installing the app](ANDROID.md).

## Issuing an update

For the laptop, merge the change into `main` on GitHub.

For the phone, commit first, because the build number is the number of commits. Then build, and hand the result to the laptop's Molly:

```powershell
cd android; .\gradlew.bat :app:assembleRelease; cd ..
```

```powershell
.\.venv\Scripts\python.exe -m molly.update --phone android\app\build\outputs\apk\release
```

The build is kept in `updates/`, which Git ignores. Always build on the same computer, because the phone only accepts updates signed with that computer's key.
