"""Counts how someone writes, and describes it in short plain sentences. No model, and no message is kept."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

LINK = re.compile(r"\b(?:https?://|www\.)\S+|\S+@\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|edu|gov|io|co|sg|in|uk|app|me|ly)\b\S*|[@#]\w+", re.I)
_SYMBOL = r"[\U0001F300-\U0001F3FA\U0001F400-\U0001FAFF\u2600-\u27BF\u2B50\u2B55]"
EMOJI = re.compile(rf"[\U0001F1E6-\U0001F1FF]{{2}}|{_SYMBOL}\ufe0f?[\U0001F3FB-\U0001F3FF]?(?:\u200d{_SYMBOL}\ufe0f?[\U0001F3FB-\U0001F3FF]?)*")
_CJK = r"\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
WORD = re.compile(rf"[{_CJK}]|[^\W_{_CJK}]+(?:['\-][^\W_{_CJK}]+)*")
LAUGH = re.compile(r"\b(?:a*(?:ha){2,}h*|(?:he){2,}h*|hah|lo+l+|lmao+|lmfao+|rofl|(?:ke){2,}k?)\b", re.I)
GREETING = re.compile(r"^(good (?:morning|afternoon|evening)|morning|h+e+y+|h+i+|hello+|hiya|yo)\b", re.I)
SIGN_OFF = re.compile(r"\b(good ?night|night night|gn|bye(?: ?bye)?|take care|see (?:you|ya)|ttyl|talk (?:soon|later)|xoxo|xx)\W*$", re.I)
WARM = re.compile(r"\b(?:thank(?:s| you)|thx|appreciate|love|miss (?:you|u)|proud|aw+|sweet|hugs?|glad|happy for|hope (?:you|u))\b|[\u2764\U0001F970\U0001F917\U0001FAF6]", re.I)
SUPPORT = re.compile(r"\b(?:(?:you|u)(?:'ve| have)? (?:got|can do) (?:this|it)|don'?t worry|no worries|it'?s ok(?:ay)?|it'?ll be (?:ok|okay|fine)|all the best|"
                     r"good luck|proud of (?:you|u)|keep going|take your time|well done|good job|jia ?you|one step|hang in there|rest well)\b", re.I)
SLANG = re.compile(r"\b(?:u|ur|gonna|wanna|gotta|lol|omg|tbh|idk|ngl|btw|pls|thx|ya|yea+h*|nah|cos|cuz|lah|leh|lor|k|okie)\b", re.I)
_COMMON = set("""a about after all also am an and any are as at be because been but by can come could day did do does doing done for from get go
going got had has have he her here him his how i i'd i'll i'm if in into is it it's its just know like made make me more my need no not now of on one or our out
over really say see she should so some something than that that's the their them then there these they think this time to today tomorrow too up
us very want was we well went were what when where which who why will with would yes you your yeah ya ok okay k hi hey hello bye thanks thank
don't didn't can't won't im dont u ur""".split())
_PRIVATE = set("""street road avenue ave blvd boulevard lane blk block apt apartment unit floor postcode zip lorong jalan two three four five six
seven eight nine ten eleven twelve hundred thousand million password pin""".split())
_DANGLING = set("a an and are as at but for from i if in is my of on or so that the to was with your".split())  # a phrase cut off here is a fragment
LONGEST = 200  # words; anything longer was probably pasted
CROWDED = 200_000


def squeeze(word: str) -> str:
    """mollyyy and Molly are the same name."""
    return re.sub(r"(.)\1+", r"\1", word.lower())


class Habits:
    def __init__(self, names: set[str]):
        self.names = {squeeze(w) for name in names for w in WORD.findall(name) if len(w) > 1 or not w.isascii()}
        self.messages = self.spoken = self.words = self.turns = self.bursts = 0
        self.lengths, self.sentences = Counter(), Counter()
        self.marks, self.emoji, self.laughs, self.hellos, self.goodbyes = (Counter() for _ in range(5))
        self.phrases: dict[str, list] = {}  # phrase -> [times, up to 3 different days]
        self.capitals, self.seen = Counter(), Counter()  # a word usually capitalised mid-sentence is a name

    def add(self, text: str, day: str, spoken: bool = False) -> None:
        """One message, or the words of one voice note, whose spelling and punctuation aren't hers."""
        text = LINK.sub("\n", text.replace("\u2019", "'"))
        words = WORD.findall(text)
        if len(words) > LONGEST or not (words or EMOJI.search(text)):
            return
        self.messages += not spoken
        self.spoken += spoken
        if SUPPORT.search(text):
            self.marks["support"] += 1
        if WARM.search(text):
            self.marks["warm"] += 1
        if not spoken:
            self._writing(text, words)
        self._phrases(text, day)

    def _writing(self, text: str, words: list[str]) -> None:
        found = EMOJI.findall(text)
        plain = EMOJI.sub("", text).strip()
        self.emoji.update(set(found))
        self.marks["emoji"] += bool(found)
        if laugh := LAUGH.search(text):
            word = laugh[0].lower()
            self.laughs["haha" if "ha" in word else "hehe" if "he" in word else "lol" if word[0:2] == "lo" else squeeze(word)] += 1
        if hello := GREETING.match(plain):
            self.hellos[squeeze(hello[1]).replace("helo", "hello").replace("god", "good")] += 1
        if bye := SIGN_OFF.search(plain):
            self.goodbyes[re.sub(r"\s+", " ", bye[1].lower())] += 1
        if not words:
            return
        self.words += len(words)
        self.lengths[len(words)] += 1
        for sentence in re.split(r"[.!?\n]+", plain):
            if n := len(WORD.findall(sentence)):
                self.sentences[n] += 1
        first = next((c for c in plain if c.isalpha()), "")
        self.marks["cased"] += first.lower() != first.upper()
        self.marks["lower"] += first.islower()
        self.marks["stop"] += plain.endswith(".") and not plain.endswith("..")
        self.marks["excited"] += "!" in plain
        self.marks["trails"] += "..." in plain or "\u2026" in plain
        self.marks["stretched"] += bool(re.search(r"([a-z])\1\1", plain, re.I))
        self.marks["slang"] += bool(SLANG.search(plain))

    def _phrases(self, text: str, day: str) -> None:
        """Whole phrases, and the ways she starts and ends them. Words from mid-sentence are subject matter, not style."""
        found = set()
        for clause in re.split(r"[.!?,;:()\"\n\u2026]+", EMOJI.sub("\n", text)):
            words = WORD.findall(clause)
            for i, w in enumerate(words):
                self.seen[w.lower()] += 1
                self.capitals[w.lower()] += i > 0 and w[0].isupper()
            low = [w.lower() for w in words]
            if 1 <= len(low) <= 4 and not (len(low) == 1 and low[0] in _COMMON):
                found.add(" ".join(low))
            for size in range(2, min(5, len(low))):
                found.update(" ".join(part) for part in (low[:size], low[-size:])
                             if not set(part) <= _COMMON and part[-1] not in _DANGLING)
        for phrase in found:
            entry = self.phrases.setdefault(phrase, [0, []])
            entry[0] += 1
            if len(entry[1]) < 3 and day not in entry[1]:
                entry[1].append(day)
        if len(self.phrases) > CROWDED:
            self.phrases = {p: e for p, e in self.phrases.items() if e[0] > 1}

    def turn(self, messages: int) -> None:
        """She sent this many messages in a row before anyone answered."""
        self.turns += 1
        self.bursts += messages >= 3

    def expressions(self, limit: int = 24) -> list[dict[str, Any]]:
        """Phrases she repeats: at least 5 times, on 3 days, with no name, number, link or address."""
        def fine(phrase: str) -> bool:
            words = phrase.split()
            return not (LAUGH.fullmatch(phrase) or GREETING.fullmatch(phrase) or len(phrase) > 40) and not any(
                squeeze(w) in self.names or squeeze(w.split("'")[0]) in self.names or any(squeeze(p) in self.names for p in w.split("-"))
                or any(c.isdigit() for c in w) or w in _PRIVATE
                or (w[0] != "i" and self.capitals[w] >= 2 and self.capitals[w] * 2 >= self.seen[w]) for w in words)
        good = {p: n for p, (n, days) in self.phrases.items() if n >= 5 and len(days) >= 3 and fine(p)}
        parts = {p for p in good for q in good if p != q and f" {p} " in f" {q} " and good[q] >= 0.7 * good[p]} if len(good) < 3000 else set()
        best = sorted((p for p in good if p not in parts), key=lambda p: -good[p] * len(p.split()) ** 0.5)[:limit]
        return [{"text": re.sub(rf"(?<=[{_CJK}]) (?=[{_CJK}])", "", p), "count": good[p]} for p in best]

    # In words
    def rate(self, mark: str) -> float:
        total = self.marks["cased"] if mark == "lower" else self.messages + (self.spoken if mark in ("warm", "support") else 0)
        return self.marks[mark] / total if total else 0.0

    def describe(self) -> dict[str, dict[str, str]]:
        """What to suggest for each style: casual as she really writes, work more formal, motivation more encouraging."""
        length, sentence = _middle(self.lengths), _middle(self.sentences)
        relaxed = (self.rate("lower") + 1 - self.rate("stop") + min(1, 3 * self.rate("slang"))) / 3
        warm, support, laughing = self.rate("warm"), self.rate("support"), sum(self.laughs.values()) / max(1, self.messages)
        burst = self.bursts / max(1, self.turns)
        tone = "Relaxed and informal" if relaxed > 0.6 else "Friendly and natural" if relaxed > 0.35 else "Polite and fairly formal"
        size = "Very short messages" if length <= 5 else "Short messages" if length <= 12 else "Medium-length messages" if length <= 25 else "Long, full messages"
        case = "Mostly lower case" if self.rate("lower") > 0.6 else "Often starts in lower case" if self.rate("lower") > 0.25 else "Normal capitals"
        habits = [t for t, on in (("few full stops", self.rate("stop") < 0.2), ("frequent exclamation marks", self.rate("excited") > 0.2),
                                  ("trails off with ...", self.rate("trails") > 0.08), ("stretches words, like sooo", self.rate("stretched") > 0.05)) if on]
        laugh = next(iter(self.laughs.most_common(1)), ("", 0))[0]
        emoji_rate = self.rate("emoji")
        often = "often" if emoji_rate > 0.3 else "sometimes" if emoji_rate > 0.08 else "rarely"
        hello, bye = (next((w for w, n in c.most_common(1) if n >= 3), "") for c in (self.hellos, self.goodbyes))
        greeting = " ".join(filter(None, (f"Opens with “{hello}”." if hello else "Usually skips greetings.", f"Signs off with “{bye}”." if bye else "")))
        faces = " ".join(e for e, n in self.emoji.most_common(6) if n >= 3)
        caring = "Thanks and reassures people often" if support + warm > 0.12 else "Kind when it matters" if support + warm > 0.04 else "Shows care in practical ways"
        writing = f"{case}{', ' + ', '.join(habits[:3]) if habits else ''}."
        return {
            "casual": {
                "tone": f"{tone}{', and warm' if warm > 0.05 else ''}.",
                "length": f"{size}, about {length} words. Sentences of about {sentence} words."
                          + (" Often splits a thought into several short lines." if burst > 0.2 else ""),
                "writing": writing, "laughter": (f"Laughs with “{laugh}”{', often' if laughing > 0.12 else ' now and then'}. " if laugh else "Rarely laughs in writing. ")
                          + f"Uses emoji {often}.", "greeting": greeting, "support": f"{caring}.", "emoji": faces},
            "work": {
                "tone": f"Polite, clear and professional{', with a little warmth' if warm > 0.05 else ''}.",
                "length": "Brief, in complete sentences." if length <= 12 else "Complete sentences in short paragraphs.",
                "writing": "Normal capitals and punctuation, no slang.", "laughter": "No laughter or emoji.",
                "greeting": "A simple greeting and a short, polite sign-off.", "support": "Appreciative, without overdoing it.", "emoji": ""},
            "motivation": {
                "tone": "Warm, calm and encouraging.", "length": "Short and gentle, with one small next step at a time.", "writing": writing,
                "laughter": "Light humour is fine, but never about the problem.", "greeting": "Goes straight to the person, with no formal opening.",
                "support": "Acknowledges how it feels first, then encourages" + (", generously." if support > 0.03 else "."), "emoji": faces}}


def _middle(counts: Counter) -> int:
    """The median of a tally of lengths."""
    half, passed = sum(counts.values()) / 2, 0
    for value in sorted(counts):
        passed += counts[value]
        if passed >= half:
            return value
    return 0
