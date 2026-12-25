package app.molly

/*
 * Names of the apps Molly knows, and how people and speech recognition get them wrong. A port of
 * molly/names.py, checked by shared/conversation-cases.json, so change them together.
 */

private val I = setOf(RegexOption.IGNORE_CASE)

class App(val id: String, val label: String, pattern: String, val fuzzy: List<String> = emptyList()) {
    val regex = Regex("\\b(?:$pattern)", I)
}

private const val NOT_EXTENSION = "(?! (?:for (?:vs|visual|intellij|kubernetes)|extension|plugin))"

val APPS = listOf(
    App("claude_code", "Claude Code",
        "(?<!google )(?<!gcp )(?:claude?|klaude?|clawed|clawd|clod|claw|cloud|clout|clode)[\\s-]?code\\b$NOT_EXTENSION", listOf("claude code")),
    App("claude", "Claude", "(?:claude|claud|klaude?)\\b"),
    App("edimension", "eDimension", "(?:e|ee)[\\s-]?dimensions?\\b|blackboard\\b", listOf("edimension")),
    App("myportal", "MyPortal", "my[\\s-]?portal\\b|(?:sutd|school|student) portal\\b", listOf("myportal")),
    App("meta_ads", "Meta Ads", "(?:meta|metta|metro|facebook|fb|instagram)[\\s-]?(?:ads?|adds|ad account|ads manager)\\b", listOf("meta ads")),
    App("whatsapp", "WhatsApp", "(?:what'?s|wats|wat's)[\\s-]?app\\b", listOf("whatsapp")),
    App("spreadsheet", "Spreadsheet", "(?:my|our|the) (?:business |sales |orders? |finance )?spread[\\s-]?sheet\\b"),
    App("website", "Website", "(?:my|our) (?:business |online )?(?:website|web ?shop|online (?:store|shop))\\b"),
    App("telegram", "Telegram", "tele[\\s-]?gram\\b", listOf("telegram")),
    App("calendar", "Google Calendar", "(?:google )?calend[ae]r\\b"),
    App("email", "Email", "(?:school |my )?(?:e[\\s-]?mails?|inbox|outlook|gmail)\\b"),
)
val APP_BY_ID = APPS.associateBy { it.id }
private val CLAUDE_IDS = setOf("claude", "claude_code")

// Words that sound like Claude but usually mean something else.
val LOOSE_CLAUDE = Regex("\\b(?:the )?(?:cloud|clod|clawed|clawd|clout|clode)s?\\b", I)
val REAL_CLOUD = Regex(
    "\\b(?:in|to|on|from|into) the cloud\\b|\\bclouds\\b|\\bcloud(?:y|flare)\\b|\\bicloud\\b|\\b(?:comput\\w*|storage|aws|azure|google|gcp|servers?|" +
        "host(?:ing|ed)|providers?|backups?|weather|sky|rain|databases?|kubernetes|saas|iaas|paas|upload\\w*|native|security|vms?)\\b", I)
private val SESSION_WORDS = Regex("\\b(?:sessions?|agents?|coding|repo|terminal|prompts?)\\b", I)
private val SPELLED = Regex("\\b(?:[A-Za-z][\\s.,\\-\\u2013]{1,3}){2,}[A-Za-z]\\b\\.?")
private val WORD = Regex("[\\p{L}\\p{N}_']+")

data class NameMatch(val app: App, val start: Int, val end: Int, val heard: String, val sure: Boolean = true)

/** C-L-A-U-D-E becomes claude. Ordinary words are untouched. */
fun joinSpelling(text: String): String = SPELLED.replace(text) { m ->
    val letters = m.value.filter { it in 'a'..'z' || it in 'A'..'Z' }
    if (letters.length >= 4) letters.lowercase() else m.value
}

/** The first app named in [text]. [topic] is what the conversation is about, if known. */
fun findName(text: String, topic: String? = null): NameMatch? {
    val found = APPS.mapNotNull { app -> app.regex.find(text)?.let { NameMatch(app, it.range.first, it.range.last + 1, it.value) } }
    // Prefer the longest name at the earliest place, so "Claude Code" beats "Claude".
    if (found.isNotEmpty()) return found.minWith(compareBy<NameMatch> { it.start }.thenBy { it.start - it.end })
    val loose = LOOSE_CLAUDE.find(text)
    if (loose != null && !REAL_CLOUD.containsMatchIn(text)) {
        fun match(id: String, sure: Boolean) = NameMatch(APP_BY_ID.getValue(id), loose.range.first, loose.range.last + 1, loose.value, sure)
        if (topic != null && topic in CLAUDE_IDS) return match(topic, true)
        if (SESSION_WORDS.containsMatchIn(text)) return match("claude_code", false)
    }
    val words = WORD.findAll(text).toList()
    for (size in listOf(2, 1)) for (i in 0..words.size - size) {
        val start = words[i].range.first
        val end = words[i + size - 1].range.last + 1
        val said = text.substring(start, end).lowercase()
        for (app in APPS) for (name in app.fuzzy)
            if (name.split(" ").size == size && said[0] == name[0] && Math.abs(name.length - said.length) <= 2 && similarity(said, name) >= 0.88)
                return NameMatch(app, start, end, text.substring(start, end))
    }
    return null
}

/** [text] with the app's proper name in place of what was heard, everywhere it was heard. */
fun replaceName(text: String, match: NameMatch): String =
    Regex("\\b${Regex.escape(match.heard)}(?![\\p{L}\\p{N}_])", I).replace(text, Regex.escapeReplacement(match.app.label))
