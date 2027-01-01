package app.molly

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageInstaller
import android.content.pm.PackageInstaller.SessionParams
import android.content.pm.PackageManager
import android.os.Build
import android.util.Log
import java.io.File
import java.io.IOException

/**
 * Checks a new version of this app and hands it to Android through an install session. The session asks Android not
 * to repeat the question the user just answered by pressing Update. Android decides: it may still ask, or refuse.
 */
open class Installer(private val context: Context) {
    private val packages = context.packageManager
    var userAction = SessionParams.USER_ACTION_NOT_REQUIRED

    /** The user has turned on "Allow from this source" for Molly. */
    open fun allowed() = packages.canRequestPackageInstalls()

    /** What is wrong with [file], in words for the user, or null. Android checks the same again when it installs. */
    open fun check(file: File, app: NewApp): String? {
        val new = packages.getPackageArchiveInfo(file.path, PackageManager.GET_SIGNING_CERTIFICATES)
            ?: return "The update isn't a complete app, so it was deleted. Press Update to fetch it again."
        val mine = packages.getPackageInfo(context.packageName, PackageManager.GET_SIGNING_CERTIFICATES)
        return when {
            new.packageName != mine.packageName -> "The file your laptop sent isn't Molly, so it was deleted."
            new.signers().isEmpty() || new.signers() != mine.signers() ->
                "This version was signed with a different key from the Molly you have, so it was deleted. Build it on the same computer as before."
            new.longVersionCode <= mine.longVersionCode -> "This version isn't newer than the one you have, so it was deleted."
            new.longVersionCode != app.code -> "This isn't the version your laptop described, so it was deleted. Press Update to try again."
            else -> null
        }
    }

    private fun PackageInfo.signers() = signingInfo?.apkContentsSigners.orEmpty().toSet()

    /** Starts installing and returns the session. What happens next arrives at [InstallReceiver]. */
    open fun commit(file: File): Int {
        val installer = packages.packageInstaller
        var id = -1
        try {
            id = installer.createSession(SessionParams(SessionParams.MODE_FULL_INSTALL).apply {
                setAppPackageName(context.packageName)
                setSize(file.length())
                setInstallReason(PackageManager.INSTALL_REASON_USER)
                setRequireUserAction(userAction)
                if (Build.VERSION.SDK_INT >= 33) setPackageSource(PackageInstaller.PACKAGE_SOURCE_OTHER)
            })
            installer.openSession(id).use { session ->
                session.openWrite("molly.apk", 0, file.length()).use { out ->
                    file.inputStream().use { it.copyTo(out, 1 shl 18) }
                    session.fsync(out)
                }
                // Mutable, because Android adds the result. Only this app's own receiver can be reached with it.
                val answer = PendingIntent.getBroadcast(context, id, Intent(context, InstallReceiver::class.java),
                    PendingIntent.FLAG_MUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
                session.commit(answer.intentSender)
            }
            return id
        } catch (e: Exception) {  // Android reports these as several unrelated kinds
            if (id >= 0) abandon(id)
            throw IOException("Android couldn't start the install", e)
        }
    }

    open fun abandon(id: Int) {
        try { packages.packageInstaller.abandonSession(id) } catch (e: RuntimeException) { Log.i("Molly", "Session $id is already over") }
    }
}

/** An answer from Android about an install, in words for the user. */
fun explain(status: Int): String = when (status) {
    PackageInstaller.STATUS_SUCCESS -> "Molly is updated."
    PackageInstaller.STATUS_PENDING_USER_ACTION -> "Android wants your OK as well. Tap Update in its window."
    PackageInstaller.STATUS_FAILURE_ABORTED -> "The update wasn't approved, so nothing changed."
    PackageInstaller.STATUS_FAILURE_BLOCKED -> "This phone blocked the update. Nothing changed."
    PackageInstaller.STATUS_FAILURE_INVALID -> "Android says the update is damaged or not signed correctly. Nothing changed."
    PackageInstaller.STATUS_FAILURE_CONFLICT -> "Android says the update doesn't match the Molly you have. Nothing changed."
    PackageInstaller.STATUS_FAILURE_STORAGE -> "There isn't enough free space to install the update. Free some up, then try again."
    PackageInstaller.STATUS_FAILURE_INCOMPATIBLE -> "This version doesn't work on this phone. Nothing changed."
    PackageInstaller.STATUS_FAILURE_TIMEOUT -> "Android took too long to install the update. Try again."
    else -> "Android couldn't install the update. Nothing changed."
}

/** Android's own installer may manage, or explain, what the session could not. It can't help with a bad file or a "no". */
fun useSystemInstaller(status: Int) = status == PackageInstaller.STATUS_FAILURE || status == PackageInstaller.STATUS_FAILURE_BLOCKED

/** Android's answers about an install that Molly started. */
class InstallReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val pending = goAsync()
        (context.applicationContext as MollyApp).update.onStatus(intent).invokeOnCompletion { pending.finish() }
    }
}
