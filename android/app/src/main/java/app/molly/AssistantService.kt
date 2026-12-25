package app.molly

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.service.voice.VoiceInteractionService
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import android.speech.RecognitionService
import android.speech.SpeechRecognizer

/*
 * Lets Android offer Molly as the digital assistant app, so the side button or a corner swipe opens the
 * voice panel. There is no wake word: nothing here listens. The panel reads nothing from the screen.
 */
class MollyInteractionService : VoiceInteractionService()

class MollySessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession = MollySession(this)
}

private class MollySession(context: Context) : VoiceInteractionSession(context) {
    override fun onCreate() { super.onCreate(); setUiEnabled(false) }
    override fun onShow(args: Bundle?, showFlags: Int) {
        super.onShow(args, showFlags)
        startAssistantActivity(Intent(context, VoiceActivity::class.java))
        hide()
    }
}

/** Android requires an assistant to name a speech service. Molly has none of its own and uses the phone's. */
class NoRecognitionService : RecognitionService() {
    override fun onStartListening(intent: Intent, callback: Callback) = callback.error(SpeechRecognizer.ERROR_CLIENT)
    override fun onCancel(callback: Callback) = Unit
    override fun onStopListening(callback: Callback) = Unit
}
