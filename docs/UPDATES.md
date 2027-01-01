# Updates

Nothing is ever installed until you press the button.

## Laptop

When a new version is on GitHub, **Update Molly** appears above Settings. Press it, read what's new, then choose **Update and restart**. Your tasks, chats and settings are not touched.

Molly only moves forward along the published history, and stops if her own files were changed on this computer. She starts the new version in the background first. If that fails, she goes back to the one you have.

## Phone

The phone gets its updates from your laptop, over the same encrypted connection it uses to sync. Nothing is downloaded from a store or website.

### What you do

1. Keep Molly open on both devices.
2. On the phone, press **Update** in the bar at the top.

That is normally all. The bar shows the download, then "Checking the new version", then "Installing". Molly closes while Android replaces her. A notification says "Molly is updated". Tap it to open her. Your tasks, chats, settings and downloaded model stay.

**The first time only**, Android needs your permission for Molly to install updates. Press **Open settings**, turn on **Allow from this source**, go back, and press **Update** again. You can turn it off again at any time. Molly then asks for it at the next update.

**Coming from build 44 or older**, the first update still works the old way, because the app you already have does the installing. Android asks "Do you want to update this app?" Tap **Update**. The steps above apply from the update after that.

### When Android may still ask

Your tap on **Update** in Molly is your approval. Molly asks Android not to ask a second time. Android only agrees when all of this is true:

- The phone has Android 12 or newer.
- The app is updating itself. Molly only ever updates Molly.
- The app has the permission `UPDATE_PACKAGES_WITHOUT_USER_ACTION`. It is built in, so there is nothing to turn on.
- The new version is made for a recent enough Android. The limit rises with each Android version. Molly is made for Android 16, which is enough for Android 12 to 17.
- **Allow from this source** is on.

Even then, Android or Samsung may still ask, or block the update. If Android asks, Molly opens its window: tap **Update** there. If the window is gone, press **Show it again**. If you have left Molly, a notification asks you to come back.

If the phone blocks the update, Molly opens Android's own installer instead and says what to tap. Samsung's **Auto Blocker** can stop that too. It protects the phone, so whether to change it is your decision. Molly never changes it. See [installing the app](ANDROID.md).

### Stopping, and lost connections

- **Cancel** stops the update and deletes what was fetched. Once it says "Installing", only Android can stop it.
- If the connection drops, Molly tries that part again a few times. If it stays down, she keeps what arrived. Press **Update** again to carry on from there.
- If the laptop gets a newer build during the download, the phone starts again with that one.

Nothing installs without your tap. There is no automatic install.

### What is checked

The phone checks that the file arrived whole. Then it checks that the file is Molly, is newer than the version you have, and is signed with the same key. Android checks the key and version again. If a check fails, the file is deleted and the Molly you have stays.

### If something goes wrong

| Molly says | What to do |
|---|---|
| The connection to your laptop was lost | Open Molly on both devices, then press **Update** |
| The update isn't on Windows any more | The laptop has a different build now. Press **Update** if it is still offered |
| The download was damaged, or isn't a complete app | Press **Update** to fetch it again |
| Signed with a different key | Build it on the same computer as before. Don't uninstall Molly to get around this, because that deletes her data on the phone |
| The version isn't newer | Nothing. You already have that version or a later one |
| Not enough free space | Free some space. An update needs about three times its own size for a moment |
| The update wasn't approved | You, or Android, said no. Press **Update** if you want to try again |
| The phone blocked the update | Follow Android's own installer, which Molly opens |
| Android hasn't said whether it worked | Close Molly and open her again. If **Update** is still offered, try again |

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

The laptop won't swap the build it offers for an older one, or for a different one with the same number. If it says so, commit your changes and build again.
