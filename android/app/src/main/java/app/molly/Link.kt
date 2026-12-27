package app.molly

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.util.Base64
import android.util.Log
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.URL
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

/** What the pairing code on Windows says: where to connect, and which certificate to accept. */
data class Pairing(val hosts: List<String>, val port: Int, val fingerprint: String, val secret: String) {
    companion object {
        fun parse(link: String): Pairing? {
            val uri = Uri.parse(link.trim())
            if (uri.scheme != "molly" || uri.host != "pair") return null
            val hosts = uri.getQueryParameter("h")?.split(",")?.filter { it.matches(Regex("[A-Za-z0-9._-]{1,253}")) }.orEmpty()
            val port = uri.getQueryParameter("p")?.toIntOrNull()?.takeIf { it in 1..65535 }
            val print = uri.getQueryParameter("f")?.takeIf { it.matches(Regex("[0-9a-f]{64}")) }
            val secret = uri.getQueryParameter("s")?.takeIf { it.length in 8..200 }
            return if (hosts.isEmpty() || port == null || print == null || secret == null) null else Pairing(hosts, port, print, secret)
        }
    }
}

data class LinkState(
    val paired: Boolean = false, val online: Boolean = false, val name: String = "Windows", val paused: Boolean = false,
    val model: String = "", val lastSync: String? = null, val problem: String = "", val newApp: NewApp? = null)

/** Windows answered, but refused. */
class LinkRefused(val code: Int, message: String) : IOException(message)

/**
 * The connection to Windows. While the app is open it keeps in touch and syncs within a second or so of a
 * change. In the background, Android runs a sync when a network returns and every 15 minutes or so.
 */
class Link(private val context: Context, private val store: Store, private val scope: CoroutineScope, private val onSynced: () -> Unit) {
    val state = MutableStateFlow(LinkState(paired = store.meta("token") != null, name = store.meta("windows_name") ?: "Windows", lastSync = store.meta("last_sync")))
    private val installed = context.packageManager.getPackageInfo(context.packageName, 0).longVersionCode
    private val syncing = Mutex()
    private val wake = Channel<Unit>(Channel.CONFLATED)
    private var loop: Job? = null

    init {
        context.getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) { wake.trySend(Unit) }
            override fun onLost(network: Network) { state.update { it.copy(online = false) } }
        })
    }

    // Requests
    private fun socketFactory(fingerprint: String) = SSLContext.getInstance("TLS").apply {
        init(null, arrayOf(object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<X509Certificate>, type: String) = throw CertificateException()
            override fun checkServerTrusted(chain: Array<X509Certificate>, type: String) {
                val seen = MessageDigest.getInstance("SHA-256").digest(chain[0].encoded).joinToString("") { "%02x".format(it) }
                if (seen != fingerprint) throw CertificateException("This is not the Windows computer you paired with")
            }
            override fun getAcceptedIssuers() = emptyArray<X509Certificate>()
        }), null)
    }.socketFactory

    private suspend fun post(host: String, port: Int, fingerprint: String, path: String, body: JSONObject, token: String?, readMs: Int = 20_000): JSONObject =
        withContext(Dispatchers.IO) {
            val connection = URL("https://$host:$port$path").openConnection() as HttpsURLConnection
            // Reads block their thread, so cancelling has to close the connection from another one.
            val closer = launch { try { awaitCancellation() } finally { connection.disconnect() } }
            try {
                connection.sslSocketFactory = socketFactory(fingerprint)
                connection.setHostnameVerifier { _, _ -> true }  // the exact certificate was already checked
                connection.connectTimeout = 3000
                connection.readTimeout = readMs
                connection.instanceFollowRedirects = false
                connection.requestMethod = "POST"
                connection.doOutput = true
                token?.let { connection.setRequestProperty("Authorization", "Bearer $it") }
                val bytes = body.toString().toByteArray()
                connection.setFixedLengthStreamingMode(bytes.size)
                connection.outputStream.use { it.write(bytes) }
                val code = connection.responseCode
                val text = (if (code < 400) connection.inputStream else connection.errorStream)?.bufferedReader()?.use { it.readText() } ?: "{}"
                val answer = try { JSONObject(text) } catch (e: org.json.JSONException) { throw IOException("Unreadable answer", e) }
                if (code != 200) throw LinkRefused(code, answer.optString("error", "Windows refused the request ($code)."))
                answer
            } catch (e: LinkRefused) { throw e } catch (e: IOException) {
                ensureActive()  // closing the connection to cancel it also ends up here, and says nothing about Windows
                Log.i("Molly", "$host$path: $e")
                throw e
            } finally {
                closer.cancel()
            }
        }

    /** Tries every address at once and uses the first that answers. Only the paired computer can. */
    private suspend fun findHost(hosts: List<String>, port: Int, fingerprint: String, path: String, body: JSONObject, token: String?): Pair<String, JSONObject> {
        val first = Channel<Any>(hosts.size)
        // Not children of this call: a blocked connection can take seconds to notice it was cancelled.
        val tries = hosts.map { host -> scope.launch {
            first.send(try { host to post(host, port, fingerprint, path, body, token) } catch (e: IOException) { e })
        } }
        try {
            var problem = IOException("No address to try")
            repeat(hosts.size) {
                when (val got = first.receive()) {
                    is IOException -> if (problem !is LinkRefused) problem = got
                    else -> @Suppress("UNCHECKED_CAST") return got as Pair<String, JSONObject>
                }
            }
            throw problem
        } finally {
            tries.forEach { it.cancel() }
        }
    }

    private suspend fun call(path: String, body: JSONObject, readMs: Int = 20_000): JSONObject {
        val token = store.meta("token") ?: throw LinkRefused(401, "Not paired")
        val port = store.meta("port")!!.toInt()
        val fingerprint = store.meta("fingerprint")!!
        val known = store.meta("host")
        if (known != null) try {
            return post(known, port, fingerprint, path, body, token, readMs)
        } catch (e: LinkRefused) { throw e } catch (e: IOException) { store.removeMeta("host") }
        val hosts = store.meta("hosts")!!.split(",")
        // Asking for status first means the real request is only ever sent to one address.
        val (host, about) = findHost(hosts, port, fingerprint, "/status", JSONObject(), token)
        store.setMeta("host", host)
        note(about)
        return post(host, port, fingerprint, path, body, token, readMs)
    }

    private fun note(about: JSONObject) {
        val hosts = about.getJSONArray("hosts").let { a -> List(a.length()) { a.getString(it) } }
        // Keep the address used to pair, because Windows may not know it (a VPN, or an emulator).
        store.setMeta("hosts", (hosts + listOfNotNull(store.meta("paired_host"))).distinct().joinToString(","))
        store.setMeta("windows_name", about.getString("name"))
        state.update { it.copy(paired = true, online = true, name = about.getString("name"), paused = about.optBoolean("paused"),
            model = about.optString("model"), problem = "", newApp = NewApp.from(about.optJSONObject("app"), installed)) }
    }

    // Pairing
    suspend fun pair(pairing: Pairing): String? = try {
        val body = JSONObject().put("secret", pairing.secret).put("device_id", store.deviceId).put("name", Build.MODEL)
        // One address at a time: the code works once, so two addresses must not race for it.
        var answer: Pair<String, JSONObject>? = null
        var problem: IOException? = null
        for (host in pairing.hosts) try {
            answer = host to post(host, pairing.port, pairing.fingerprint, "/pair", body, null)
            break
        } catch (e: LinkRefused) { throw e } catch (e: IOException) { problem = e }
        val (host, about) = answer ?: throw problem ?: IOException()
        syncing.withLock {
            if (store.meta("windows_id") != about.getString("device_id")) store.forgetSync()
            for ((key, value) in mapOf("windows_id" to about.getString("device_id"), "token" to about.getString("token"),
                "port" to pairing.port.toString(), "fingerprint" to pairing.fingerprint, "host" to host, "paired_host" to host)) store.setMeta(key, value)
            note(about)
        }
        schedulePeriodic()
        kick()
        null
    } catch (e: LinkRefused) {
        e.message
    } catch (e: IOException) {
        "I can't reach Windows. Check that both devices are on the same Wi-Fi, that Molly is open on Windows, and that " +
            "Windows Firewall allows Molly on private networks."
    }

    fun unpair() {
        for (key in listOf("token", "fingerprint", "hosts", "host", "paired_host", "port", "windows_id")) store.removeMeta(key)
        WorkManager.getInstance(context).cancelAllWorkByTag(TAG)
        state.value = LinkState()
    }

    /** Copies a new version of this app from Windows, a piece at a time. */
    suspend fun fetchApp(app: NewApp, to: File, progress: (Float) -> Unit) = withContext(Dispatchers.IO) {
        to.outputStream().use { out ->
            var done = 0L
            while (done < app.size) {
                val answer = call("/app", JSONObject().put("sha256", app.sha256).put("offset", done), readMs = 60_000)
                val piece = Base64.decode(answer.getString("data"), Base64.DEFAULT)
                if (piece.isEmpty()) throw IOException("The download ended early")
                out.write(piece)
                done += piece.size
                progress(done.toFloat() / app.size)
            }
        }
    }

    // Syncing
    /** Sends and receives everything outstanding. Returns false if Windows can't be reached. */
    suspend fun sync(): Boolean {
        if (!state.value.paired) return false
        try {
            syncing.withLock {
                do {
                    val sent = store.outgoing()
                    val answer = call("/sync", JSONObject().put("since", store.pulled).put("changes", sent))
                    val changes = answer.getJSONObject("changes")
                    store.accept(sent, changes)
                    note(answer)
                } while (sent.getBoolean("has_more") || changes.getBoolean("has_more"))
                val now = nowIso()
                store.setMeta("last_sync", now)
                state.update { it.copy(lastSync = now) }
            }
            onSynced()
            return true
        } catch (e: LinkRefused) {
            state.update { it.copy(online = false, problem = e.message ?: "") }
        } catch (e: IOException) {
            state.update { it.copy(online = false, problem = "") }
        }
        return false
    }

    /** Call after any change here. */
    fun kick() {
        if (!state.value.paired) return
        wake.trySend(Unit)
        // If Windows is away, or the app closes first, Android runs this once there is a network.
        WorkManager.getInstance(context).enqueueUniqueWork("sync-now", ExistingWorkPolicy.REPLACE,
            OneTimeWorkRequestBuilder<SyncWorker>().addTag(TAG).setInitialDelay(5, TimeUnit.SECONDS).setConstraints(NETWORK)
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS).build())
    }

    fun schedulePeriodic() {
        if (state.value.paired) WorkManager.getInstance(context).enqueueUniquePeriodicWork("sync-regularly", ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES).addTag(TAG).setConstraints(NETWORK).build())
    }

    /** Runs while the app is on screen. */
    fun open() {
        if (loop?.isActive == true) return
        loop = scope.launch {
            var pause = 3_000L
            while (true) {
                if (!state.value.paired || !sync()) {
                    withTimeoutOrNull(pause) { wake.receive() }
                    pause = (pause * 2).coerceAtMost(30_000)
                    continue
                }
                pause = 3_000
                waitForChange()
            }
        }
    }

    fun close() { loop?.cancel(); loop = null }

    /** Returns when either side has something new, or the connection drops. */
    private suspend fun waitForChange() {
        val remote = scope.launch {  // also not a child, for the same reason
            try {
                while (true) {
                    val answer = call("/wait", JSONObject().put("since", store.pulled), readMs = 35_000)
                    note(answer)
                    if (answer.getBoolean("changed")) break
                }
            } catch (e: CancellationException) { throw e } catch (_: IOException) {
                state.update { it.copy(online = false) }
                delay(1000)
            }
            wake.trySend(Unit)
        }
        try {
            wake.receive()
            delay(50)  // let several quick edits travel together
        } finally {
            remote.cancel()
        }
    }

    private companion object {
        const val TAG = "molly-sync"
        val NETWORK = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
    }
}

class SyncWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val molly = applicationContext as MollyApp
        val reached = molly.link.sync()
        molly.reminders.run()
        // Keep checking, less and less often, while something is unsent or Windows still owes an answer.
        val waiting = (!reached && molly.store.unsent() > 0) || molly.store.jobs().any { it["status"] in OPEN_JOB }
        return if (molly.link.state.value.paired && waiting) Result.retry() else Result.success()
    }
}
