package app.molly

import android.app.Activity
import android.app.Application
import android.content.ComponentCallbacks2
import android.os.Bundle
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/** Holds the parts of Molly that outlive a screen. */
class MollyApp : Application() {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val main = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    lateinit var store: Store private set
    lateinit var control: Control private set
    lateinit var actions: Actions private set
    lateinit var reminders: Reminders private set
    lateinit var link: Link private set
    lateinit var update: AppUpdate private set
    lateinit var llm: Llm private set
    lateinit var voice: Voice private set
    lateinit var assistant: Assistant private set
    lateinit var mics: Mics private set
    lateinit var handsFree: HandsFree private set
    lateinit var calls: Calls private set
    lateinit var media: Media private set
    private var visible = 0
    val onScreen get() = visible > 0

    override fun onCreate() {
        super.onCreate()
        store = Store(this)
        control = Control(store)
        actions = Actions(store)
        reminders = Reminders(this, store, control)
        link = Link(this, store, scope, ::onSynced)
        update = AppUpdate(this, store, scope, Installer(this), link::fetchApp)
        llm = Llm(this, store, scope)
        voice = Voice(this, store, { go -> if (handsFree.holds) main.launch { handsFree.letGo(); go() } else go() }) { heard ->
            if (!assistant.submit(heard, "voice")) voice.state.value = Voice.State(problem = "Molly is paused. Press Resume first.", heard = heard)
        }
        mics = Mics(this, store)
        handsFree = HandsFree(PhoneSurroundings(this), mics, spotters(this), scope, Dispatchers.Main)
        // A call comes first: whatever Molly was hearing or saying ends.
        calls = Calls(this, store, scope, handsFree, say = { text, then -> voice.cancel(); voice.hush(); voice.say(text, then) }, hush = { voice.hush() })
        media = Media(this)
        assistant = Assistant(store, control, actions, link, llm, voice, media, main, calls::stop, ::changed)
        scope.launch { reminders.run() }
        link.schedulePeriodic()
        registerActivityLifecycleCallbacks(object : ActivityLifecycleCallbacks {
            override fun onActivityStarted(a: Activity) { if (visible++ == 0) { link.open(); reminders.clearNews(); handsFree.begin() } }
            override fun onActivityStopped(a: Activity) { if (--visible == 0) { link.close(); voice.cancel(); if (store.unsent() > 0) link.kick() } }
            override fun onActivityCreated(a: Activity, b: Bundle?) = Unit
            override fun onActivityResumed(a: Activity) = Unit
            override fun onActivityPaused(a: Activity) = Unit
            override fun onActivitySaveInstanceState(a: Activity, b: Bundle) = Unit
            override fun onActivityDestroyed(a: Activity) = Unit
        })
    }

    /** After anything changes here: reset the reminder alarm and tell Windows. */
    fun changed() { scope.launch { reminders.run(); link.kick() } }

    /** After changes arrive from Windows. */
    private fun onSynced() {
        reminders.run()
        val since = store.meta("answers_seen") ?: nowIso().also { store.setMeta("answers_seen", it) }
        val finished = store.query("SELECT * FROM job WHERE status IN ('done','failed') AND finished_at>? ORDER BY finished_at", since)
        for (job in finished) {
            store.setMeta("answers_seen", job.text("finished_at"))
            if (visible == 0) reminders.answered(job)
            else if (job["status"] == "done") assistant.speak(job.text("result"), store.get("message", job.text("message_id"))?.get("source") ?: "typed")
        }
    }

    override fun onTrimMemory(level: Int) {
        super.onTrimMemory(level)
        if (level >= ComponentCallbacks2.TRIM_MEMORY_BACKGROUND) scope.launch { llm.releaseIfIdle() }
    }
}
