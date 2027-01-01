package app.molly

import android.Manifest
import android.app.NotificationManager
import android.content.Intent
import android.media.AudioManager
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test

/** The parts that need Android: the real microphone, the service and its notification. Only for an emulator, as it uses the app's own settings. */
class HandsFreeDeviceTest {
    private val tools = InstrumentationRegistry.getInstrumentation()
    private val app = tools.targetContext.applicationContext as MollyApp

    @Before fun allow() {
        for (p in listOf(Manifest.permission.RECORD_AUDIO) + if (android.os.Build.VERSION.SDK_INT >= 33) listOf(Manifest.permission.POST_NOTIFICATIONS) else emptyList())
            tools.uiAutomation.grantRuntimePermission(app.packageName, p)
    }
    @After fun off() { tools.runOnMainSync { HandsFreeService.current?.stopSelf() } }

    private fun until(what: String, check: () -> Boolean) {
        repeat(100) { if (check()) return; Thread.sleep(100) }
        fail("Waited for: $what")
    }

    @Test fun phoneMicrophoneOpensReadsAndCloses() {
        tools.runOnMainSync { tools.targetContext.startActivity(Intent(app, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
        until("on screen") { app.onScreen }
        app.mics.open(Mics.PHONE).use { sound ->
            repeat(5) { assertEquals(RATE / 10, sound.read().size) }
            assertEquals(Mics.PHONE.name, sound.name)
        }
        assertEquals(AudioManager.MODE_NORMAL, app.getSystemService(AudioManager::class.java).mode)
    }

    @Test fun withoutTheListenerItStaysOff() {
        assertEquals(HandsFree.MISSING, runBlocking { app.handsFree.turnOn() })
        assertFalse(app.handsFree.enabled)
    }

    /** Android crashes an app that stops such a service too early, so this must survive. */
    @Test fun aServiceThatIsOffStopsItself() {
        tools.runOnMainSync { app.startActivity(Intent(app, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
        until("on screen") { app.onScreen }
        app.startForegroundService(Intent(app, HandsFreeService::class.java))
        Thread.sleep(3000)
        assertNull(HandsFreeService.current)
        assertTrue(app.getSystemService(NotificationManager::class.java).activeNotifications.none { it.id == HandsFreeService.ID })
    }
}
