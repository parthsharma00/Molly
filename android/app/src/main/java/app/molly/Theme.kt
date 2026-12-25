package app.molly

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.unit.dp

// The same colours as the Windows app.
private val Light = lightColorScheme(
    primary = Color(0xFF1F6B4F), onPrimary = Color.White, primaryContainer = Color(0xFFE0EEE7), onPrimaryContainer = Color(0xFF123F2E),
    secondaryContainer = Color(0xFFE0EEE7), onSecondaryContainer = Color(0xFF1F6B4F), background = Color.White, onBackground = Color(0xFF17211C),
    surface = Color.White, onSurface = Color(0xFF17211C), onSurfaceVariant = Color(0xFF56635C), surfaceContainer = Color(0xFFF1F4F2),
    surfaceContainerHigh = Color(0xFFE6EBE8), surfaceContainerHighest = Color(0xFFDCE3DF), surfaceVariant = Color(0xFFDCE3DF), surfaceContainerLow = Color(0xFFF7F9F8), outline = Color(0xFF7C8982), outlineVariant = Color(0xFFD5DCD8),
    error = Color(0xFFB3261E), onError = Color.White, errorContainer = Color(0xFFFBE9E7), onErrorContainer = Color(0xFF5C120D))
private val Dark = darkColorScheme(
    primary = Color(0xFF7FD1AE), onPrimary = Color(0xFF0D2219), primaryContainer = Color(0xFF24392F), onPrimaryContainer = Color(0xFFCDEBDD),
    secondaryContainer = Color(0xFF24392F), onSecondaryContainer = Color(0xFF7FD1AE), background = Color(0xFF161A18), onBackground = Color(0xFFE8EEEA),
    surface = Color(0xFF161A18), onSurface = Color(0xFFE8EEEA), onSurfaceVariant = Color(0xFF9FADA6), surfaceContainer = Color(0xFF101312),
    surfaceContainerHigh = Color(0xFF252C29), surfaceContainerHighest = Color(0xFF323B37), surfaceVariant = Color(0xFF323B37), surfaceContainerLow = Color(0xFF1F2522), outline = Color(0xFF7A8781), outlineVariant = Color(0xFF36403B),
    error = Color(0xFFF2857B), onError = Color(0xFF2A0906), errorContainer = Color(0xFF3B2220), onErrorContainer = Color(0xFFFAD9D5))

@Composable
fun MollyTheme(content: @Composable () -> Unit) =
    MaterialTheme(colorScheme = if (isSystemInDarkTheme()) Dark else Light, content = content)

private fun icon(path: String) = ImageVector.Builder("icon", 24.dp, 24.dp, 24f, 24f)
    .addPath(PathParser().parsePathString(path).toNodes(), fill = SolidColor(Color.Black)).build()

object Icons {
    val Chat = icon("M20,2H4c-1.1,0 -2,0.9 -2,2v18l4,-4h14c1.1,0 2,-0.9 2,-2V4C22,2.9 21.1,2 20,2z")
    val Today = icon("M19,3h-1V1h-2v2H8V1H6v2H5C3.89,3 3,3.9 3,5v14c0,1.1 0.89,2 2,2h14c1.1,0 2,-0.9 2,-2V5C21,3.9 20.1,3 19,3zM19,19H5V8h14V19zM7,10h5v5H7z")
    val Tasks = icon("M9,16.17L4.83,12l-1.42,1.41L9,19 21,7l-1.41,-1.41z")
    val Memory = icon("M17,3H7c-1.1,0 -2,0.9 -2,2v16l7,-3 7,3V5c0,-1.1 -0.9,-2 -2,-2z")
    val Activity = icon("M3,13h2v-2H3v2zM3,17h2v-2H3v2zM3,9h2V7H3v2zM7,13h14v-2H7v2zM7,17h14v-2H7v2zM7,7v2h14V7H7z")
    val Mic = icon("M12,14c1.66,0 2.99,-1.34 2.99,-3L15,5c0,-1.66 -1.34,-3 -3,-3S9,3.34 9,5v6c0,1.66 1.34,3 3,3zM17.3,11c0,3 -2.54,5.1 -5.3,5.1S6.7,14 6.7,11L5,11c0,3.41 2.72,6.23 6,6.72L11,21h2v-3.28c3.28,-0.48 6,-3.3 6,-6.72h-1.7z")
    val Send = icon("M2.01,21L23,12 2.01,3 2,10l15,2 -15,2z")
    val Stop = icon("M6,6h12v12H6z")
    val Pause = icon("M6,19h4V5H6v14zM14,5v14h4V5h-4z")
    val Play = icon("M8,5v14l11,-7z")
    val Back = icon("M20,11H7.83l5.59,-5.59L12,4l-8,8 8,8 1.41,-1.41L7.83,13H20v-2z")
    val Close = icon("M19,6.41L17.59,5 12,10.59 6.41,5 5,6.41 10.59,12 5,17.59 6.41,19 12,13.41 17.59,19 19,17.59 13.41,12z")
    val Settings = icon("M19.14,12.94c0.04,-0.3 0.06,-0.61 0.06,-0.94c0,-0.32 -0.02,-0.64 -0.07,-0.94l2.03,-1.58c0.18,-0.14 0.23,-0.41 0.12,-0.61l-1.92,-3.32c-0.12,-0.22 -0.37,-0.29 -0.59,-0.22l-2.39,0.96c-0.5,-0.38 -1.03,-0.7 -1.62,-0.94L14.4,2.81c-0.04,-0.24 -0.24,-0.41 -0.48,-0.41h-3.84c-0.24,0 -0.43,0.17 -0.47,0.41L9.25,5.35C8.66,5.59 8.12,5.92 7.63,6.29L5.24,5.33c-0.22,-0.08 -0.47,0 -0.59,0.22L2.74,8.87C2.62,9.08 2.66,9.34 2.86,9.48l2.03,1.58C4.84,11.36 4.8,11.69 4.8,12s0.02,0.64 0.07,0.94l-2.03,1.58c-0.18,0.14 -0.23,0.41 -0.12,0.61l1.92,3.32c0.12,0.22 0.37,0.29 0.59,0.22l2.39,-0.96c0.5,0.38 1.03,0.7 1.62,0.94l0.36,2.54c0.05,0.24 0.24,0.41 0.48,0.41h3.84c0.24,0 0.44,-0.17 0.47,-0.41l0.36,-2.54c0.59,-0.24 1.13,-0.56 1.62,-0.94l2.39,0.96c0.22,0.08 0.47,0 0.59,-0.22l1.92,-3.32c0.12,-0.22 0.07,-0.47 -0.12,-0.61L19.14,12.94zM12,15.6c-1.98,0 -3.6,-1.62 -3.6,-3.6s1.62,-3.6 3.6,-3.6s3.6,1.62 3.6,3.6S13.98,15.6 12,15.6z")
}
