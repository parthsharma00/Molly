"""Names of the apps Molly knows, and how people and speech recognition get them wrong.

"Cloud code" is how Whisper usually writes "Claude Code". A bare "cloud" is only read as
Claude when the conversation points that way, so real questions about cloud computing are
left alone. When both readings are plausible the match is unsure, and Molly asks.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class App:
    id: str
    label: str
    pattern: str  # spellings that always mean this app
    fuzzy: tuple[str, ...] = ()  # long names safe to match with a typo


APPS = [
    App("claude_code", "Claude Code",
        r"(?<!google )(?<!gcp )(?:claude?|klaude?|clawed|clawd|clod|claw|cloud|clout|clode)[\s-]?code\b(?! (?:for (?:vs|visual|intellij|kubernetes)|extension|plugin))",
        ("claude code",)),
    App("claude", "Claude", r"(?:claude|claud|klaude?)\b"),
    App("edimension", "eDimension", r"(?:e|ee)[\s-]?dimensions?\b|blackboard\b", ("edimension",)),
    App("myportal", "MyPortal", r"my[\s-]?portal\b|(?:sutd|school|student) portal\b", ("myportal",)),
    App("meta_ads", "Meta Ads", r"(?:meta|metta|metro|facebook|fb|instagram)[\s-]?(?:ads?|adds|ad account|ads manager)\b", ("meta ads",)),
    App("whatsapp", "WhatsApp", r"(?:what'?s|wats|wat's)[\s-]?app\b", ("whatsapp",)),
    App("spreadsheet", "Spreadsheet", r"(?:my|our|the) (?:business |sales |orders? |finance )?spread[\s-]?sheet\b"),
    App("website", "Website", r"(?:my|our) (?:business |online )?(?:website|web ?shop|online (?:store|shop))\b"),
    App("telegram", "Telegram", r"tele[\s-]?gram\b", ("telegram",)),
    App("calendar", "Google Calendar", r"(?:google )?calend[ae]r\b"),
    App("email", "Email", r"(?:school |my )?(?:e[\s-]?mails?|inbox|outlook|gmail)\b"),
]
BY_ID = {a.id: a for a in APPS}
_PATTERNS = [(a, re.compile(rf"\b(?:{a.pattern})", re.I)) for a in APPS]
_CLAUDE_IDS = {"claude", "claude_code"}

# Words that sound like Claude but usually mean something else.
_LOOSE = re.compile(r"\b(?:the )?(?:cloud|clod|clawed|clawd|clout|clode)s?\b", re.I)
_REAL_CLOUD = re.compile(
    r"\b(?:in|to|on|from|into) the cloud\b|\bclouds\b|\bcloud(?:y|flare)\b|\bicloud\b|\b(?:comput\w*|storage|aws|azure|google|gcp|servers?|"
    r"host(?:ing|ed)|providers?|backups?|weather|sky|rain|databases?|kubernetes|saas|iaas|paas|upload\w*|native|security|vms?)\b", re.I)
_SESSION_WORDS = re.compile(r"\b(?:sessions?|agents?|coding|repo|terminal|prompts?)\b", re.I)
_SPELLED = re.compile(r"\b(?:[A-Za-z][\s.,\-\u2013]{1,3}){2,}[A-Za-z]\b\.?")


@dataclass
class Match:
    app: App
    start: int
    end: int
    heard: str
    sure: bool = True


def join_spelling(text: str) -> str:
    """C-L-A-U-D-E becomes claude. Ordinary words are untouched."""
    def join(m: re.Match) -> str:
        letters = re.sub(r"[^A-Za-z]", "", m[0])
        return letters.lower() if len(letters) >= 4 else m[0]
    return _SPELLED.sub(join, text)


def find(text: str, topic: str | None = None) -> Match | None:
    """The first app named in text. topic is what the conversation is about, if known."""
    found = [Match(app, m.start(), m.end(), m[0]) for app, pattern in _PATTERNS if (m := pattern.search(text))]
    if found:
        # Prefer the longest name at the earliest place, so "Claude Code" beats "Claude".
        return min(found, key=lambda m: (m.start, m.start - m.end))
    if (m := _LOOSE.search(text)) and not _REAL_CLOUD.search(text):
        if topic in _CLAUDE_IDS:
            return Match(BY_ID[topic], m.start(), m.end(), m[0])
        if _SESSION_WORDS.search(text):
            return Match(BY_ID["claude_code"], m.start(), m.end(), m[0], sure=False)
    words = list(re.finditer(r"[\w']+", text))
    for size in (2, 1):
        for i in range(len(words) - size + 1):
            start, end = words[i].start(), words[i + size - 1].end()
            said = text[start:end].lower()
            for app in APPS:
                for name in app.fuzzy:
                    if len(name.split()) == size and said[0] == name[0] and abs(len(name) - len(said)) <= 2 \
                            and difflib.SequenceMatcher(None, said, name).ratio() >= 0.88:
                        return Match(app, start, end, text[start:end])
    return None


def replace(text: str, match: Match) -> str:
    """text with the app's proper name in place of what was heard, everywhere it was heard."""
    return re.sub(rf"\b{re.escape(match.heard)}(?!\w)", match.app.label, text, flags=re.I)
