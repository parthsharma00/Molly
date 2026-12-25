package app.molly

import java.time.DateTimeException
import java.time.DayOfWeek
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.format.TextStyle
import java.time.temporal.ChronoUnit
import java.util.Locale

/*
 * Plain-English dates without a model. A port of molly/when.py: shared/command-cases.json checks that
 * both give the same answers, so change them together. Day-first dates (25/12) are assumed.
 */

private val I = setOf(RegexOption.IGNORE_CASE)
private val DAYS = DayOfWeek.entries.map { it.name.lowercase() }
private val MONTHS = java.time.Month.entries.map { it.name.lowercase() }
private val HOURS = "one two three four five six seven eight nine ten eleven twelve".split(" ")
private val NUMBERS: Map<String, Double> =
    ("zero " + HOURS.joinToString(" ")).split(" ").withIndex().associate { it.value to it.index.toDouble() } + mapOf(
        "a" to 1.0, "an" to 1.0, "half an" to 0.5, "half a" to 0.5, "a couple of" to 2.0, "fifteen" to 15.0,
        "twenty" to 20.0, "thirty" to 30.0, "forty" to 40.0, "forty five" to 45.0, "forty-five" to 45.0,
        "fifty" to 50.0, "sixty" to 60.0, "ninety" to 90.0)

private val NUM = "(?:\\d+(?:\\.\\d+)?|" + NUMBERS.keys.sortedByDescending { it.length }.joinToString("|") + ")"
private val AMOUNT = "($NUM)\\s*((?:minutes?|mins?|hours?|hrs?|days?|weeks?))\\b"
private val MONTH = "(" + MONTHS.joinToString("|") { "$it|${it.take(3)}" + if (it == "september") "|sept" else "" } + ")\\b\\.?"
private const val PRE = "(?:\\b(?:on|by|due|for|before)\\s+)?"
private const val YEAR = "(?:,?\\s+(20\\d\\d))?"
private const val AT = "(?:\\b(?:at|by|around|before)\\s+)?"

private val RELATIVE = listOf(
    Regex("\\bin\\s+$AMOUNT(?:\\s*(?:and\\s+)?$AMOUNT)?", I),
    Regex("\\b$AMOUNT(?:\\s*(?:and\\s+)?$AMOUNT)?\\s+from now\\b", I))
private val ISO_DATE = Regex("$PRE\\b(20\\d\\d)-(\\d\\d)-(\\d\\d)(?:T(?=\\d)|\\b)", I)
private val SLASH_DATE = Regex("$PRE\\b(\\d{1,2})/(\\d{1,2})(?:/(20\\d\\d))?\\b", I)
private val DAY_MONTH = Regex("$PRE\\b(?:the\\s+)?(\\d{1,2})(?:st|nd|rd|th)?\\s+(?:of\\s+)?$MONTH$YEAR", I)
private val MONTH_DAY = Regex("$PRE\\b$MONTH\\s+(\\d{1,2})(?:st|nd|rd|th)?\\b(?!:)$YEAR", I)
private val NAMED = Regex("$PRE\\b(day after tomorrow|tomorrow|today|tonight|next week)\\b", I)
private val WEEKDAY = Regex("$PRE\\b(?:(this|next)\\s+)?(${DAYS.joinToString("|")})\\b", I)
private val SHORT_DAY = Regex("\\b(?:(?:on|by|due|for|before)\\s+(?:(this|next)\\s+)?|(this|next)\\s+)" +
    "(mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)\\b", I)
private val CLOCK = Regex("$AT\\b(\\d{1,2})(?:[:.](\\d\\d))?\\s*(a\\.?m\\b\\.?|p\\.?m\\b\\.?)", I)
private val CLOCK24 = Regex("$AT\\b(\\d{1,2}):(\\d\\d)(?::\\d\\d)?\\b", I)
private val BARE_HOUR = Regex("\\bat\\s+(\\d{1,2}|${HOURS.joinToString("|")})(?:\\s+o'?clock)?\\b(?!\\s*[%/.:]\\d)", I)
private val NOON = Regex("$AT\\b(noon|midday|midnight)\\b", I)
private val PART = Regex("\\b(?:in the |this )?(morning|afternoon|evening|night)\\b", I)
private val PART_TIME = mapOf("morning" to 9, "afternoon" to 14, "evening" to 18, "night" to 20)

/** A moment in local time. [rest] is the text with the date and time taken out. */
data class When(val at: LocalDateTime, val hasTime: Boolean, val rest: String) {
    val due: String get() = if (hasTime) iso(at.atZone(ZoneId.systemDefault()).toInstant()) else at.toLocalDate().toString()
}

/** The date and time in [text], or null when there is none or it is not a real date. */
fun parseWhen(text: String, now: LocalDateTime = LocalDateTime.now()): When? = try {
    Parser(text, now.truncatedTo(ChronoUnit.MINUTES)).parse()
} catch (_: DateTimeException) { null } catch (_: IllegalArgumentException) { null } catch (_: ArithmeticException) { null }

private class Parser(var text: String, val now: LocalDateTime) {
    val today: LocalDate = now.toLocalDate()

    fun take(pattern: Regex): List<String>? {
        val m = pattern.find(text) ?: return null
        text = text.substring(0, m.range.first) + " " + text.substring(m.range.last + 1)
        return m.groupValues
    }

    fun parse(): When? {
        for (pattern in RELATIVE) {
            val m = take(pattern) ?: continue
            var delta = delta(m[1], m[2])
            if (m[3].isNotEmpty()) delta += delta(m[3], m[4])
            if (listOf(m[2], m[4]).filter { it.isNotEmpty() }.all { it[0].lowercaseChar() in "dw" }) {
                val day = today.plusDays(delta.toDays())
                val clock = clock(day, false)
                return When(day.atTime(clock ?: LocalTime.MIDNIGHT), clock != null, tidy(text))
            }
            return When(now + delta, true, tidy(text))
        }
        var day: LocalDate? = null
        var tonight = false
        take(ISO_DATE)?.let { day = LocalDate.of(it[1].toInt(), it[2].toInt(), it[3].toInt()) }
            ?: take(DAY_MONTH)?.let { day = monthDate(it[1].toInt(), month(it[2]), it[3]) }
            ?: take(MONTH_DAY)?.let { day = monthDate(it[2].toInt(), month(it[1]), it[3]) }
            ?: take(SLASH_DATE)?.let { day = monthDate(it[1].toInt(), it[2].toInt(), it[3]) }
            ?: take(NAMED)?.let {
                val word = it[1].lowercase()
                tonight = word == "tonight"
                day = today.plusDays(mapOf("day after tomorrow" to 2L, "tomorrow" to 1L, "next week" to 7L)[word] ?: 0L)
                if (word.startsWith("day after")) text = text.replace(Regex("\\bthe\\s*$"), "")
            }
            ?: take(WEEKDAY)?.let { day = weekday(it[2], it[1]) }
            ?: take(SHORT_DAY)?.let { day = weekday(it[3], it[1].ifEmpty { it[2] }) }
        val clock = clock(day, tonight)
        val on = day
        if (on == null) {
            if (clock == null) return null
            val at = today.atTime(clock)
            return When(if (at <= now) at.plusDays(1) else at, true, tidy(text))
        }
        return When(on.atTime(clock ?: LocalTime.MIDNIGHT), clock != null, tidy(text))
    }

    private fun clock(day: LocalDate?, tonight: Boolean): LocalTime? {
        take(CLOCK)?.let {
            val hour = it[1].toInt()
            require(hour in 1..12)
            take(PART)
            return LocalTime.of(hour % 12 + if (it[3].lowercase().startsWith("p")) 12 else 0, it[2].ifEmpty { "0" }.toInt())
        }
        take(NOON)?.let { return LocalTime.of(if (it[1].lowercase() == "midnight") 0 else 12, 0) }
        val hour: Int
        var minute = 0
        var literal = false
        val exact = take(CLOCK24)
        if (exact != null) {
            hour = exact[1].toInt()
            minute = exact[2].toInt()
            literal = exact[1].length == 2 && exact[1][0] == '0'
        } else {
            val bare = take(BARE_HOUR)
            if (bare == null) {
                take(PART)?.let { return LocalTime.of(PART_TIME.getValue(it[1].lowercase()), 0) }
                if (tonight) return if (now.hour < 20) LocalTime.of(20, 0) else now.plusHours(1).toLocalTime()
                return null
            }
            hour = number(bare[1]).toInt()
        }
        val part = take(PART)
        if (literal || hour > 12 || hour == 0) return LocalTime.of(hour, minute)
        // No am or pm: use the part of the day if given, else the next time it comes round.
        if (part != null || tonight) {
            val pm = tonight || part!![1].lowercase() != "morning"
            return LocalTime.of(hour % 12 + if (pm) 12 else 0, minute)
        }
        if (day == null || day == today) {
            for (option in listOf(hour % 12, hour % 12 + 12)) {
                val time = LocalTime.of(option, minute)
                if (today.atTime(time) > now) return time
            }
            if (day == today) return LocalTime.of(hour % 12 + 12, minute)
        }
        return LocalTime.of(hour % 12 + if (hour == 12 || hour < 8) 12 else 0, minute)
    }

    private fun monthDate(day: Int, month: Int, year: String): LocalDate {
        if (year.isNotEmpty()) return LocalDate.of(year.toInt(), month, day)
        val found = LocalDate.of(today.year, month, day)
        return if (found >= today) found else LocalDate.of(today.year + 1, month, day)
    }

    private fun weekday(name: String, qualifier: String): LocalDate {
        val index = DAYS.indexOfFirst { it.startsWith(name.take(3).lowercase()) }
        val current = today.dayOfWeek.value - 1
        if (qualifier.lowercase() == "next") return today.plusDays((7 - current + index).toLong())
        return today.plusDays(Math.floorMod(index - current, 7).let { if (it == 0) 7 else it }.toLong())
    }
}

private fun number(text: String): Double = NUMBERS[text.lowercase()] ?: text.toDouble()

private fun delta(amount: String, unit: String): Duration {
    val minutes = number(amount) * when (unit[0].lowercaseChar()) { 'm' -> 1; 'h' -> 60; 'd' -> 1440; else -> 10080 }
    return Duration.ofMillis((minutes * 60_000).toLong())
}

private fun month(name: String): Int = MONTHS.indexOfFirst { it.startsWith(name.take(3).lowercase()) } + 1

private fun tidy(text: String): String =
    text.replace(Regex("\\s+"), " ").trim(*" ,.;:!?-".toCharArray()).replace(Regex("\\s+([,.;!?])"), "$1")

private val REPEATS = listOf(
    Triple("weekdays", Regex("\\b(?:every weekday|on weekdays|weekdays)\\b", I), ""),
    Triple("daily", Regex("\\b(?:every ?day|daily)\\b", I), ""),
    Triple("daily", Regex("\\bevery (morning|afternoon|evening|night)\\b", I), "$1"),
    Triple("weekly", Regex("\\bevery (${DAYS.joinToString("|")})\\b", I), "$1"),
    Triple("weekly", Regex("\\b(?:every week|weekly)\\b", I), ""))

/** Pulls a repeat rule out of [text], leaving any day or time for [parseWhen]. */
fun parseRepeat(text: String): Pair<String?, String> {
    for ((name, pattern, replacement) in REPEATS)
        if (pattern.containsMatchIn(text)) return name to pattern.replaceFirst(text, replacement)
    return null to text
}

/** The next time a repeating reminder is due, on the local clock. */
fun nextOccurrence(due: LocalDateTime, repeat: String, after: LocalDateTime): LocalDateTime {
    val step = if (repeat == "weekly") 7L else 1L
    var next = due
    if (next <= after) next = next.plusDays(step * (Duration.between(next, after).toDays() / step + 1))
    while (repeat == "weekdays" && next.dayOfWeek >= DayOfWeek.SATURDAY) next = next.plusDays(step)
    return next
}

// Stored times
private val ISO: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'").withZone(ZoneOffset.UTC)

/** UTC with exactly three decimals, so text order is time order on both devices. */
fun iso(at: Instant): String = ISO.format(at)
fun nowIso(): String = iso(Instant.now())
fun local(text: String): LocalDateTime = LocalDateTime.ofInstant(Instant.parse(text), ZoneId.systemDefault())

fun dueDay(due: String): LocalDate = if (due.length == 10) LocalDate.parse(due) else local(due).toLocalDate()
fun isOverdue(due: String): Boolean =
    if (due.length == 10) dueDay(due) < LocalDate.now() else Instant.parse(due) < Instant.now()

fun clockText(at: LocalDateTime): String = at.format(DateTimeFormatter.ofPattern("h:mm a", Locale.ENGLISH))

fun friendly(due: String): String {
    val today = LocalDate.now()
    val day = dueDay(due)
    val label = when (ChronoUnit.DAYS.between(today, day)) {
        -1L -> "yesterday"
        0L -> "today"
        1L -> "tomorrow"
        in 2..6 -> day.dayOfWeek.getDisplayName(TextStyle.FULL, Locale.ENGLISH)
        else -> day.format(DateTimeFormatter.ofPattern(if (day.year == today.year) "EEE d MMM" else "EEE d MMM yyyy", Locale.ENGLISH))
    }
    return if (due.length == 10) label else "$label at ${clockText(local(due))}"
}
