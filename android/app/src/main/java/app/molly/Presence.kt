package app.molly

import android.provider.Settings
import androidx.compose.foundation.Canvas
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.pow
import kotlin.math.sin

/** How high the ribbon swings, how fast it flows, how much of it is your colour, and how much colour there is. The same as on Windows. */
enum class Mood(val swing: Float, val speed: Float, val yours: Float, val colour: Float) {
    Ready(0.34f, 0.45f, 0.5f, 1f), Listening(0.28f, 1.5f, 1f, 1f), Thinking(0.46f, 2.6f, 0.5f, 1f), Speaking(0.36f, 1.5f, 0f, 1f), Paused(0.03f, 0f, 0f, 0f)
}

fun mood(paused: Boolean, voice: Voice.State, busy: Boolean) = when {
    paused -> Mood.Paused
    voice.listening -> Mood.Listening
    voice.working || busy -> Mood.Thinking
    voice.speaking -> Mood.Speaking
    else -> Mood.Ready
}

private class Ribbon(mood: Mood) {
    var swing = mood.swing; var speed = mood.speed; var yours = mood.yours; var colour = mood.colour; var loud = 0f; var phase = 0f
    fun step(seconds: Float, to: Mood, level: Float) {
        val near = (seconds * 5).coerceAtMost(1f)
        swing += (to.swing - swing) * near; speed += (to.speed - speed) * near
        yours += (to.yours - yours) * near; colour += (to.colour - colour) * near
        loud += (level - loud) * (seconds * 12).coerceAtMost(1f)
        phase += seconds * speed
    }
}

/** Blue at 0, violet halfway, rose at 1. */
private fun flow(t: Float) = if (t < 0.5f) lerp(Flow[0], Flow[1], t * 2) else lerp(Flow[1], Flow[2], t * 2 - 1)

/** Molly's ribbon: rose while she hears you, blue while she speaks, every colour while she thinks, flat and grey while paused. */
@Composable
fun Presence(mood: Mood, modifier: Modifier, level: Float = 0f) {
    val context = LocalContext.current
    val still = remember { Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f }
    val ribbon = remember { Ribbon(mood) }
    val target by rememberUpdatedState(mood)
    val loudness by rememberUpdatedState(level)
    var frame by remember { mutableLongStateOf(0L) }
    LaunchedEffect(still, mood) {
        if (still) { ribbon.step(1f, mood, 0f); frame++; return@LaunchedEffect }
        var last = withFrameNanos { it }
        val began = last
        // A paused ribbon settles and then stops drawing.
        while (target != Mood.Paused || last - began < 2_000_000_000L) withFrameNanos { now ->
            ribbon.step(((now - last) / 1e9f).coerceAtMost(0.1f), target, loudness)
            last = now
            frame = now
        }
    }
    val grey = MaterialTheme.colorScheme.onSurfaceVariant
    Canvas(modifier.semantics { contentDescription = "Molly is ${mood.name.lowercase()}" }) {
        frame  // redraws on every step
        val middle = size.height / 2
        val reach = middle * (ribbon.swing + ribbon.loud * 0.7f).coerceAtMost(1f) * 0.94f
        val steps = 72
        val lean = 0.5f * (1 - abs(ribbon.yours - 0.5f) * 1.6f)
        for ((i, wave) in WAVES.withIndex()) {
            val path = Path()
            fun point(n: Int, side: Int): Pair<Float, Float> {
                val t = n.toFloat() / steps
                val fade = sin(PI.toFloat() * t).coerceAtLeast(0f).pow(1.5f)  // thin at both ends
                val turn = wave[0] * 2 * PI.toFloat() * t + wave[2] + ribbon.phase * wave[1]
                val thick = (1.5f + middle * (0.10f + 0.16f * ribbon.swing) * (1 + sin(turn * 0.7f + i))) * fade
                return t * size.width to middle + sin(turn) * reach * fade + side * thick
            }
            for (n in 0..steps) point(n, -1).let { (x, y) -> if (n == 0) path.moveTo(x, y) else path.lineTo(x, y) }
            for (n in steps downTo 0) point(n, 1).let { (x, y) -> path.lineTo(x, y) }
            path.close()
            fun tone(share: Float) = lerp(grey, flow(share.coerceIn(0f, 1f)), ribbon.colour.coerceIn(0f, 1f)).copy(alpha = wave[3])
            drawPath(path, Brush.horizontalGradient(0.1f to tone(ribbon.yours - lean), 0.5f to tone(ribbon.yours), 0.9f to tone(ribbon.yours + lean)))
        }
    }
}

private val WAVES = listOf(floatArrayOf(1.5f, 1f, 0f, 0.38f), floatArrayOf(2.1f, -0.8f, 1.9f, 0.52f), floatArrayOf(1.2f, 1.35f, 4f, 0.76f))
