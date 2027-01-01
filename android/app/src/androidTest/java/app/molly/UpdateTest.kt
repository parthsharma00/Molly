package app.molly

import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.ParcelFileDescriptor
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancel
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import java.io.File
import java.io.IOException
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Updating this app, with a stand-in for the laptop. Most tests also use a stand-in for Android's installer. The last
 * ones use the real one, but only with packages it has to refuse, so the app under test is never replaced.
 *
 * The .bin files are empty apps signed with a throwaway key: other-key is app.molly with a very high version, older is
 * app.molly version 1, and other-app is a different package.
 */
class UpdateTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val real: Context = instrumentation.targetContext
    private val molly = real.applicationContext as MollyApp
    private val opened = CopyOnWriteArrayList<Intent>()
    private val context = object : ContextWrapper(real) { override fun startActivity(intent: Intent) { opened += intent } }
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val mine = real.packageManager.getPackageInfo(real.packageName, 0)
    private val next = mine.longVersionCode + 1
    private lateinit var store: Store
    private lateinit var update: AppUpdate
    private val installer = FakeInstaller()
    @Volatile private var fetches = 0

    private inner class FakeInstaller : Installer(real) {
        @Volatile var allow = true
        @Volatile var problem: String? = null
        @Volatile var refuses = false
        @Volatile var checking: () -> Unit = {}
        val committed = CopyOnWriteArrayList<ByteArray>()
        val abandoned = CopyOnWriteArrayList<Int>()
        override fun allowed() = allow
        override fun check(file: File, app: NewApp): String? { checking(); return problem }
        override fun commit(file: File): Int { if (refuses) throw IOException("No session"); committed += file.readBytes(); return SESSION + committed.size - 1 }
        override fun abandon(id: Int) { abandoned += id }
    }

    @Before fun open() {
        real.deleteDatabase("update-test.db")
        store = Store(real, "update-test.db")
        update = with { it.writeBytes(DATA) }
        update.folder.deleteRecursively()
    }
    @After fun close() { scope.cancel(); update.folder.deleteRecursively(); store.close(); real.deleteDatabase("update-test.db") }

    private fun with(installer: Installer = this.installer, fetch: suspend (File) -> Unit) =
        AppUpdate(context, store, scope, installer) { _, to, _ -> fetches++; fetch(to) }
    private fun hash(data: ByteArray) = File(real.cacheDir, "hash").run { writeBytes(data); sha256(this).also { delete() } }
    private fun offer(data: ByteArray = DATA) = NewApp(next, "9", data.size.toLong(), hash(data))
    private fun fixture(name: String) = instrumentation.context.assets.open(name).use { it.readBytes() }
    private fun files() = update.folder.listFiles().orEmpty().toList()

    private fun eventually(what: String, seconds: Int = 10, test: () -> Boolean) {
        val until = System.nanoTime() + seconds * 1_000_000_000L
        while (!test()) { if (System.nanoTime() > until) fail("$what; now ${update.state.value}"); Thread.sleep(10) }
    }
    private fun reaches(step: Step, seconds: Int = 10) = eventually("Never reached $step", seconds) { update.state.value.step == step }
    private fun says(status: Int, session: Int = SESSION + installer.committed.size - 1, confirm: Intent? = null) {
        val answer = Intent().putExtra(PackageInstaller.EXTRA_SESSION_ID, session).putExtra(PackageInstaller.EXTRA_STATUS, status)
        confirm?.let { answer.putExtra(Intent.EXTRA_INTENT, it) }
        update.onStatus(answer)
    }
    private fun installing() {
        val before = installer.committed.size
        update.start(offer())
        eventually("Nothing was committed") { installer.committed.size > before }
    }

    // Installer.check, with real files
    private fun checked(data: ByteArray, code: Long): String? {
        val file = File(real.cacheDir, "check.apk")
        return try { file.writeBytes(data); Installer(real).check(file, NewApp(code, "9", data.size.toLong(), hash(data))) } finally { file.delete() }
    }

    @Test fun aFileThatIsNotAnAppIsRefused() {
        assertNotNull(checked(ByteArray(5000) { it.toByte() }, next))
        assertNotNull(checked(ByteArray(0), next))
        assertNotNull(checked(fixture("other-key.bin").let { it.copyOf(it.size / 2) }, 2_000_000))
    }

    @Test fun aDifferentAppIsRefused() {
        val problem = checked(fixture("other-app.bin"), 2_000_000)
        assertTrue("$problem", problem!!.contains("isn't Molly"))
    }

    @Test fun anotherKeyIsRefused() {
        val problem = checked(fixture("other-key.bin"), 2_000_000)
        assertTrue("$problem", problem!!.contains("different key"))
    }

    @Test fun theSameVersionIsRefused() {  // the app's own file: right package and key, but nothing new
        val file = File(mine.applicationInfo!!.sourceDir)
        val problem = Installer(real).check(file, NewApp(mine.longVersionCode, "9", file.length(), ""))
        assertTrue("$problem", problem!!.contains("newer"))
        assertNotNull(Installer(real).check(file, NewApp(next, "9", file.length(), "")))
    }

    @Test fun anOlderVersionIsRefused() {
        assertNotNull(checked(fixture("older.bin"), 1))
        assertNotNull(checked(fixture("older.bin"), next))
    }

    // The steps, with a stand-in for Android's installer
    @Test fun aGoodUpdateIsFetchedCheckedAndHandedOver() {
        installing()
        assertEquals(Step.INSTALLING, update.state.value.step)
        assertArrayEquals(DATA, installer.committed.single())
        says(PackageInstaller.STATUS_SUCCESS)
        reaches(Step.IDLE)
        assertTrue(opened.isEmpty())
    }

    @Test fun aWrongHashIsDeletedAndNeverInstalled() {
        update = with { it.writeBytes(DATA.copyOf().also { d -> d[100] = 0 }) }
        update.start(offer())
        reaches(Step.FAILED)
        assertTrue(files().isEmpty())
        assertTrue(installer.committed.isEmpty() && opened.isEmpty())
    }

    @Test fun aFileThatFailsTheCheckIsDeletedAndNeverInstalled() {
        installer.problem = "Not Molly"
        update.start(offer())
        reaches(Step.FAILED)
        assertEquals("Not Molly", update.state.value.text)
        assertTrue(files().isEmpty())
        assertTrue(installer.committed.isEmpty() && opened.isEmpty())
    }

    @Test fun nothingIsFetchedWithoutPermission() {
        installer.allow = false
        update.start(offer())
        reaches(Step.ALLOW)
        Thread.sleep(200)
        assertEquals(0, fetches)
        assertTrue("settings open only when asked", opened.isEmpty())
        installer.allow = true
        installing()
    }

    @Test fun cancellingStopsTheFetchAndCleansUp() {
        val waiting = CompletableDeferred<Unit>()
        update = with { it.writeBytes(DATA.copyOf(9)); waiting.complete(Unit); awaitCancellation() }
        update.start(offer())
        eventually("The fetch never began") { waiting.isCompleted }
        update.cancel()
        eventually("The partial file stayed") { files().isEmpty() }
        reaches(Step.IDLE)
        assertTrue(installer.committed.isEmpty())
    }

    /** A network read takes a moment to notice it was cancelled, so the old fetch is still ending when the new one begins. */
    @Test fun updateRightAfterCancelStartsAgain() {
        for (ending in listOf(0L, 0L, 0L, 30L, 300L)) {
            val waiting = CompletableDeferred<Unit>()
            var first = true
            update = with {
                if (first) { first = false; it.writeBytes(DATA.copyOf(9)); waiting.complete(Unit); try { awaitCancellation() } finally { Thread.sleep(ending) } }
                else { it.writeBytes(DATA); Thread.sleep(ending * 2) }
            }
            update.start(offer())
            eventually("The fetch never began") { waiting.isCompleted }
            update.cancel()
            installing()
            Thread.sleep(50)  // the cancelled one must not tidy away the new one
            assertEquals("ending after $ending ms", Step.INSTALLING, update.state.value.step)
            assertArrayEquals(DATA, installer.committed.last())
            assertTrue(installer.abandoned.isEmpty())
            says(PackageInstaller.STATUS_FAILURE_INVALID)
            reaches(Step.FAILED)
        }
    }

    @Test fun cancellingWhileCheckingInstallsNothing() {
        val checking = CountDownLatch(1); val go = CountDownLatch(1)
        installer.checking = { checking.countDown(); go.await(5, TimeUnit.SECONDS) }
        update.start(offer())
        assertTrue(checking.await(5, TimeUnit.SECONDS))
        assertEquals(Step.CHECKING, update.state.value.step)
        update.cancel()
        go.countDown()
        eventually("The file stayed") { files().isEmpty() }
        Thread.sleep(200)
        assertEquals(Step.IDLE, update.state.value.step)
        assertTrue(installer.committed.isEmpty())
    }

    @Test fun aLostConnectionKeepsThePartialFile() {
        var half = true
        var resumedFrom = -1L
        update = with { if (half) { it.writeBytes(DATA.copyOf(DATA.size / 2)); throw IOException("gone") } else { resumedFrom = it.length(); it.writeBytes(DATA) } }
        update.start(offer())
        reaches(Step.FAILED)
        assertEquals(DATA.size / 2L, files().single().length())
        half = false
        installing()
        assertEquals(DATA.size / 2L, resumedFrom)
    }

    @Test fun aRefusalFromTheLaptopIsShownInItsOwnWords() {
        update = with { throw LinkRefused(410, "That update was replaced by a newer one. Try again.") }
        update.start(offer())
        reaches(Step.FAILED)
        assertEquals("That update was replaced by a newer one. Try again.", update.state.value.text)
    }

    /** Nothing of the app is on screen here, so Android's own window waits for the button. */
    @Test fun androidsQuestionIsExplainedAndCanBeShown() {
        installing()
        says(PackageInstaller.STATUS_PENDING_USER_ACTION, confirm = Intent("its.question"))
        reaches(Step.CONFIRM)
        assertTrue(update.state.value.text.contains("Tap Update"))
        assertTrue("opened from the background", opened.isEmpty())
        update.showConfirmation()
        update.showConfirmation()
        assertEquals(listOf("its.question", "its.question"), opened.map { it.action })
        update.cancel()
        eventually("The session was left open") { installer.abandoned.contains(SESSION) }
        reaches(Step.IDLE)
    }

    @Test fun sayingNoChangesNothingAndUpdateWorksAgain() {
        installing()
        says(PackageInstaller.STATUS_PENDING_USER_ACTION, confirm = Intent("its.question"))
        reaches(Step.CONFIRM)
        says(PackageInstaller.STATUS_FAILURE_ABORTED)
        reaches(Step.FAILED)
        assertEquals(explain(PackageInstaller.STATUS_FAILURE_ABORTED), update.state.value.text)
        assertTrue("no fallback after a no", opened.isEmpty())
        installing()
        assertEquals("the checked file is used again", 1, fetches)
        assertEquals(2, installer.committed.size)
    }

    @Test fun aBlockedInstallFallsBackToAndroidsInstaller() {
        installing()
        says(PackageInstaller.STATUS_FAILURE_BLOCKED)
        reaches(Step.CONFIRM)
        assertTrue(update.state.value.text, update.state.value.text.contains("Auto Blocker"))
        update.showConfirmation()
        val window = opened.single()
        assertEquals(Intent.ACTION_VIEW, window.action)
        assertEquals("content", window.data!!.scheme)
        assertNotEquals(0, window.flags and Intent.FLAG_GRANT_READ_URI_PERMISSION)
        assertArrayEquals(DATA, real.contentResolver.openInputStream(window.data!!)!!.use { it.readBytes() })
    }

    @Test fun aSessionThatCannotBeMadeFallsBackToo() {
        installer.refuses = true
        update.start(offer())
        reaches(Step.CONFIRM)
        update.showConfirmation()
        assertEquals(Intent.ACTION_VIEW, opened.single().action)
    }

    @Test fun otherFailuresAreFinal() {
        for (status in listOf(PackageInstaller.STATUS_FAILURE_INVALID, PackageInstaller.STATUS_FAILURE_CONFLICT,
            PackageInstaller.STATUS_FAILURE_STORAGE, PackageInstaller.STATUS_FAILURE_INCOMPATIBLE)) {
            installing()
            says(status)
            reaches(Step.FAILED)
            assertEquals(explain(status), update.state.value.text)
        }
        assertTrue(opened.isEmpty())
    }

    @Test fun answersAboutOtherSessionsAreIgnored() {
        installing()
        says(PackageInstaller.STATUS_FAILURE_INVALID, session = SESSION + 50)
        says(PackageInstaller.STATUS_SUCCESS, session = -1)
        Thread.sleep(300)
        assertEquals(Step.INSTALLING, update.state.value.step)
    }

    // Android's real installer, with packages it has to refuse
    /** Skips Molly's own check, so that Android's is the one being tested. The answer comes through the real receiver. */
    private fun givenToAndroid(data: ByteArray, answered: (AppUpdate.State) -> Boolean) {
        shell("appops set ${real.packageName} REQUEST_INSTALL_PACKAGES allow")
        val android = real.packageManager.packageInstaller
        android.mySessions.forEach { android.abandonSession(it.sessionId) }  // left by an interrupted run
        val field = MollyApp::class.java.getDeclaredField("update").apply { isAccessible = true }
        val before = field.get(molly)
        update = with(object : Installer(real) { override fun check(file: File, app: NewApp): String? = null }) { it.writeBytes(data) }
        try {
            field.set(molly, update)
            update.start(offer(data))
            eventually("No answer from Android", 30) { answered(update.state.value) }
        } finally {
            update.cancel()
            eventually("A session was left open") { android.mySessions.isEmpty() }
            field.set(molly, before)
        }
        val now = real.packageManager.getPackageInfo(real.packageName, 0)
        assertEquals(mine.longVersionCode, now.longVersionCode)
        assertEquals(mine.lastUpdateTime, now.lastUpdateTime)
    }
    private fun shell(command: String) = ParcelFileDescriptor.AutoCloseInputStream(instrumentation.uiAutomation.executeShellCommand(command)).use { it.readBytes() }

    @Test fun androidRefusesAFileThatIsNotAnApp() = givenToAndroid(ByteArray(20_000) { (it * 7).toByte() }) {
        it.step == Step.FAILED && it.text == explain(PackageInstaller.STATUS_FAILURE_INVALID)
    }

    /** Android never installs this silently. It may refuse at once, or ask first and refuse after a yes. */
    @Test fun androidDoesNotInstallAnotherKeyByItself() = givenToAndroid(fixture("other-key.bin")) { it.step == Step.FAILED || it.step == Step.CONFIRM }

    private companion object {
        const val SESSION = 70_000
        val DATA = ByteArray(5000) { (it % 127).toByte() }
    }
}
