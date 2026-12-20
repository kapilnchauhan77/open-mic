"""Instant, deterministic dictation cleanup.

`clean(text)` returns (cleaned_text, flags). An empty flag list means the rules
fully handled the dictation and Claude is not needed. Any flag means Claude
should clean the original text instead.

The rules handle what can be done safely without understanding the meaning:
hesitations, stutters, "cut that", "new line"/"new paragraph", spoken
punctuation, times, simple self-corrections ("3 pm, actually 4 pm"), filler
asides (", you know,"), and counted lists with a clear lead-in. Anything left
that needs judgment is flagged: other corrections, other fillers, ambiguous
commands or lists, and words not in the dictionary.
Length alone never sends a dictation to Claude.
"""
import os
import re

HESITATIONS = r"(?:um+|uh+|uhm+|umm+|erm+|er|ah+|hmm+|mm+|mhm)"
CUT_COMMAND = r"(?:cut|scratch|delete|strike|remove|forget)\s+that"
COMMAND_PREFIX = r"(?:(?:no|oh|wait|okay|ok)[,]?\s+)*"
NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
}
# Doubled words that are often correct English: never collapse these.
LEGIT_DOUBLES = {"had", "that", "is", "do", "very", "really", "so", "no", "bye", "ha", "knock",
                 "yes", "go", "well", "zero", "oh"} | set(NUMBERS)

# Left in the text after the rules ran, these still need Claude.
LEFTOVER_PATTERNS = {
    "self-correction": r"\b(?:actually|i mean|no wait|wait|sorry|rather|or rather|i meant|correction)\b",
    "discourse-filler": r"\b(?:basically|literally|i guess)\b",
    "spoken-punctuation": r"\b(?:comma|period|full stop|question mark|exclamation (?:mark|point)|colon|semicolon|open quote|close quote|quote|unquote|dash|hyphen)\b",
    "spoken-case": r"\b(?:all caps|capital|caps)\b",
}
# "like", "you know", "kind of" and "sort of" are fillers only in some places.
# After these words they are ordinary English ("I like it", "do you know").
LEGIT_BEFORE = {
    "like": {"i", "you", "we", "they", "he", "she", "people", "users", "would", "i'd", "we'd",
             "you'd", "they'd", "look", "looks", "looked", "looking", "seem", "seems", "seemed",
             "feel", "feels", "felt", "sound", "sounds", "sounded", "something", "anything",
             "nothing", "more", "less", "much", "don't", "doesn't", "didn't", "not", "really",
             "also", "things", "stuff", "dislike", "lot", "what", "exactly"},
    "you know": {"do", "did", "don't", "didn't", "if", "as", "would", "will", "let", "should",
                 "could", "can", "might", "whether", "that", "when", "how", "what", "so"},
    "kind of": {"what", "this", "that", "any", "some", "the", "a", "which", "same", "every",
                "these", "those", "one", "different", "right", "wrong", "other", "certain"},
}
LEGIT_BEFORE["sort of"] = LEGIT_BEFORE["kind of"]

HERE = os.path.dirname(os.path.abspath(__file__))
KNOWN_WORDS_FILE = os.path.join(HERE, "known-words.txt")  # your additions, one per line


def _load_words():
    words = set()
    for path in ("/usr/share/dict/words", KNOWN_WORDS_FILE):
        try:
            with open(path) as f:
                words.update(w.strip().lower() for w in f if w.strip() and not w.startswith("#"))
        except OSError:
            pass
    return words


DICTIONARY = _load_words()
EXTRA_KNOWN = set()  # filled by the service from Hex's vocabulary

SUFFIXES = (("n't", ""), ("'s", ""), ("'re", ""), ("'ll", ""), ("'ve", ""), ("'d", ""), ("'m", ""),
            ("ies", "y"), ("ied", "y"), ("es", ""), ("s", ""), ("ed", ""), ("ed", "e"),
            ("ing", ""), ("ing", "e"), ("ly", ""), ("er", ""), ("ers", ""), ("est", ""),
            ("ier", "y"), ("iest", "y"), ("ily", "y"), ("iness", "y"), ("ness", ""),
            ("ment", ""), ("ments", ""), ("able", ""), ("able", "e"), ("ally", "al"))


def is_known(word):
    w = word.lower().strip("'")
    if len(w) <= 2 or w in DICTIONARY or w in EXTRA_KNOWN:
        return True
    if word.isupper():  # acronyms: API, GCP
        return True
    for suf, rep in SUFFIXES:
        if w.endswith(suf):
            stem = w[: -len(suf)] + rep
            if stem in DICTIONARY or stem in EXTRA_KNOWN:
                return True
            # doubled consonant: "dropping" -> "drop", "planned" -> "plan"
            if suf in ("ing", "ed", "er") and len(stem) > 2 and stem[-1] == stem[-2] and stem[:-1] in DICTIONARY:
                return True
    return False


def unknown_words(text):
    return [w for w in re.findall(r"[A-Za-z][A-Za-z']*", text) if not is_known(w)]


def _prev_word(s):
    m = re.search(r"([A-Za-z']+)[^A-Za-z']*$", s)
    return m.group(1).lower() if m else ""


def _leftover_flags(text):
    low = text.lower()
    flags = []
    for name, pat in LEFTOVER_PATTERNS.items():
        for m in re.finditer(pat, low):
            # "the trial period", "a comma": the word itself, kept on purpose.
            if name == "spoken-punctuation" and _prev_word(low[: m.start()]) in PERIOD_NOUN_BEFORE:
                continue
            flags.append(name)
            break
    for phrase, legit in LEGIT_BEFORE.items():
        for m in re.finditer(rf"\b{phrase}\b", low):
            if _prev_word(low[: m.start()]) not in legit:
                if "discourse-filler" not in flags:
                    flags.append("discourse-filler")
                return flags
    return flags


def _remove_hesitations(text):
    # "Um, so" / "so, uh, the" / "uh the": drop the filler and one adjacent comma.
    def drop(m):
        word, prev = m.group(2), _prev_word(m.string[: m.start(2)])
        before = m.string[: m.start(2)].rstrip()
        if (word.isupper() and len(word) > 1) or (before[-1:].isdigit()) or prev in ARTICLES | {"to", "in"}:
            return m.group(0)
        return m.group(1)
    text = re.sub(rf"(?i)(^|[\s(])({HESITATIONS})[,.]?(?=\s|$)", drop, text)
    text = re.sub(rf"(?i),\s*({HESITATIONS})\b", "", text)
    return text


def _remove_stutters(text):
    def fix(m):
        word = m.group(1)
        return m.group(0) if word.lower() in LEGIT_DOUBLES or word.isdigit() else word
    return re.sub(r"(?i)\b([a-z']+)(?:[\s,]+\1\b)+", fix, text)


REQUEST_BEFORE = {"please", "you", "to", "don't", "didn't", "never", "will", "should", "must",
                  "can", "could", "would", "and", "just", "not"}


def _apply_cuts(text):
    """Delete the sentence or clause said just before "cut that".

    Returns (text, ok). ok is False when a command is ambiguous, such as
    "delete that file", where "that" is followed by more of the same clause.
    """
    pattern = re.compile(rf"(?i)\b{COMMAND_PREFIX}{CUT_COMMAND}\b")
    while True:
        m = pattern.search(text)
        if not m:
            return text, True
        after = text[m.end():]
        # "delete that" / "remove that" are usually real requests ("Can you
        # delete that?"), and so is any command inside a request or a question.
        if re.match(r"(?i)(?:delete|remove)", m.group(0).split()[-2]):
            return text, False
        if _prev_word(text[: m.start()]) in REQUEST_BEFORE or re.match(r"\s*\?", after):
            return text, False
        lead = text[: m.start()].rstrip()
        if lead and lead[-1] not in ".,!?;:\n":
            return text, False  # "I cut that." / "We can't forget that the...": a sentence
        # "cut that the onboarding...": Hex dropped the punctuation, but a new
        # clause starts right after "that", so it is still the command.
        new_clause = re.match(r"\s+(?:the|a|an|i|we|it|it's|let's|you|they|my|our)\b", after, re.I)
        if not (re.match(r"\s*([.,!?]|$)", after) or new_clause):
            return text, False  # "cut that wire": an instruction, not a command
        before = text[:m.start()].rstrip()
        before = re.sub(r"[,;:]$", "", before).rstrip()
        # Strip the command's own trailing punctuation.
        after = re.sub(r"^\s*[.,!?]", "", after).lstrip()
        # Drop the last sentence of `before` (ignoring its own end punctuation).
        inner = before.rstrip(".!?")
        boundary = max(inner.rfind(". "), inner.rfind("! "), inner.rfind("? "), inner.rfind("\n"))
        kept = inner[: boundary + 1] if boundary >= 0 else ""
        text = (kept.rstrip() + " " + after).strip()


def _apply_layout(text):
    """"new line" / "new paragraph" when said as a standalone command."""
    ok = True

    def repl(m):
        return "\n\n" if "paragraph" in m.group(2).lower() else "\n"

    standalone = re.compile(
        r"(?i)(^|[.,!?]\s*|\s)(new line|new paragraph|next paragraph)\s*(?=[.,!?]|$|(?-i:\s+[A-Z]))"
    )
    text = standalone.sub(lambda m: (m.group(1).rstrip() if m.group(1).strip() else "") + repl(m), text)
    if re.search(r"(?i)\b(new line|new paragraph|next paragraph)\b", text):
        ok = False
    text = re.sub(r"\n[ \t]*[.,]?[ \t]*", "\n", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return text, ok


ARTICLES = {"a", "an", "the", "this", "that", "each", "every", "one", "same", "per"}
# "the trial period ends": after these words "period" is the noun, not the mark.
PERIOD_NOUN_BEFORE = ARTICLES | {"trial", "grace", "day", "week", "month", "year", "time", "waiting",
                                 "notice", "billing", "cooling", "holding", "vesting", "review",
                                 "my", "your", "his", "her", "its", "our", "their"}


def _spoken_punctuation(text):
    """"send it by Friday question mark" -> "send it by Friday?"."""
    def make(symbol, ok):
        def fix(m):
            prev = _prev_word(m.string[: m.start()])
            return symbol if ok(prev, m.string[m.end():]) else m.group(0)
        return fix

    def after_word(prev, after):
        return bool(prev) and prev not in PERIOD_NOUN_BEFORE

    def at_end(after):
        return bool(re.match(r"[ \t]*[.,?!]?[ \t]*(?:$|\n|[A-Z])", after))

    marks = [
        (r"question mark", "?", lambda p, a: after_word(p, a) and at_end(a)),
        (r"exclamation (?:mark|point)", "!", lambda p, a: after_word(p, a) and at_end(a)),
        (r"full stop", ".", after_word),
        (r"semicolon", ";", after_word),
        (r"comma", ",", lambda p, a: after_word(p, a) and not re.match(r"\s*(separated|delimited)", a, re.I)),
    ]
    for phrase, symbol, ok in marks:
        text = re.sub(rf"(?i)[ \t]*,?[ \t]*\b{phrase}\b[ \t]*[.,]?", make(symbol, ok), text)
    return text


def _times(text):
    """"three pm", "3 p. M.", "3 P.M." -> "3 pm"."""
    def fix(m):
        hour, after = m.group(1), m.string[m.end():]
        if m.group(2).lower() == "a" and not m.group(3) and re.match(r"\s+I\b", after):
            return m.group(0)  # "which one am I"
        hour = str(NUMBERS[hour.lower()]) if hour.lower() in NUMBERS else hour
        end = "." if m.group(4) and re.match(r"\s+[A-Z]|\s*$", after) else ""
        return f"{hour} {m.group(2).lower()}m{end}"
    hours = "|".join(NUMBERS) + r"|\d{1,2}(?::\d{2})?"
    # The trailing "." of "p.m." is dropped; _tidy re-adds a full stop at the end.
    return re.sub(rf"(?i)\b({hours})\s*([ap])(\.?)\s?m\b(\.?)", fix, text)


VALUE_KINDS = [
    ("time", r"\d{1,2}(?::\d{2})? ?[ap]m"),
    ("money", r"\$\d[\d,]*(?:\.\d+)?"),
    ("percent", r"\d+(?:\.\d+)? ?(?:%|percent)"),
    ("weekday", r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"),
    ("relative-day", r"today|tonight|tomorrow"),
    ("month", r"january|february|march|april|june|july|august|september|october|november|december"),
    ("number", r"\d+(?:\.\d+)?|" + "|".join(list(NUMBERS) + ["twenty", "thirty", "forty", "fifty", "hundred"])),
]
VALUE = "(?:" + "|".join(p for _, p in VALUE_KINDS) + ")"
CORRECTION = r"(?:actually|no(?=[ \t]*,)|nope(?=[ \t]*,)|wait|sorry|oops|i mean|i meant|or rather|rather)"


def _kind(value):
    for kind, pat in VALUE_KINDS:
        if re.fullmatch(pat, value, re.I):
            return kind
    return None


def _self_corrections(text):
    """"at 3 pm, actually no, make it 4 pm" -> "at 4 pm": two values of the
    same kind with only correction words between them keep the second."""
    # A comma or full stop must separate the values ("option 2 no 3" is left
    # alone), and the corrected value must end the clause ("4 pm works too" is not
    # a correction). Left alone, any "actually"/"sorry" still sends it to Claude.
    pattern = re.compile(
        rf"(?i)(?<![\w$])({VALUE})(?!\w)[ \t]*[,.][ \t]*(?:{CORRECTION}\b[ \t]*[,.]?[ \t]*)+"
        rf"(?:(?:make|change|move) (?:it|that)(?: to)?[ \t]+|(?:it's|it is|let's say|say)[ \t]+)?"
        rf"(?<![\w$])({VALUE})(?!\w)(?=[ \t]*(?:[.!?;]|$|\n|,[ \t]*$))"
    )

    def fix(m):
        if _prev_word(m.string[: m.start()]) in ("or", "and", "to"):
            return m.group(0)  # "Tuesday or Wednesday, actually Friday": a choice
        return m.group(2) if _kind(m.group(1)) == _kind(m.group(2)) else m.group(0)
    return pattern.sub(fix, text)


def _discourse_fillers(text):
    """Remove fillers only where they are plainly asides."""
    # ", like," / ", basically," / ", you know," in the middle of a sentence.
    text = re.sub(r"(?i),\s*(?:basically|literally|you know),\s*", " ", text)
    # ", you know." at the end of a sentence.
    text = re.sub(r"(?i),\s*you know(?=\s*(?:[.!?]|$))", "", text)
    # "You know, ..." / "Like, ..." / "Basically ..." opening a sentence.
    text = re.sub(r"(?i)(^|[.!?]\s+)(?:you know|like),\s*", r"\1", text)
    text = re.sub(r"(?i)(^|[.!?]\s+|\bso,?\s+)(?:basically|literally),\s*", r"\1", text)
    return text


LIST_NOUNS = (r"\b(?:things|items|steps|points|reasons|tasks|options|ideas|priorities|goals|issues|"
              r"questions|problems|changes|bugs|features|todos?|to-dos?|agenda|list|following)\b")


def _lists(text):
    """Counted items with a clear lead-in become a numbered list.

    Returns (text, state): "done", "none", or "unsure" (counting words that
    may or may not be a list, so Claude decides).
    """
    unsure = False
    for family in (NUMBERS, ORDINALS):
        markers = [(m.start(), m.end(), family[m.group(2).lower()], bool(m.group(1)))
                   for m in re.finditer(rf"(?i)\b(number\s+)?({'|'.join(family)})\b", text)]
        firsts = [i for i, mk in enumerate(markers) if mk[2] == 1]
        if not firsts:
            continue
        run = markers[firsts[0]:]
        if len(run) < 2:
            continue
        if [mk[2] for mk in run] != list(range(1, len(run) + 1)):
            unsure = True  # extra or out-of-order counting words
            continue
        pre = text[: run[0][0]].rstrip()
        items = [text[a[1]:b[0]] for a, b in zip(run, run[1:])]
        tail = text[run[-1][1]:]
        end = re.search(r"[.!?](?:\s|$)|\n", tail)
        items.append(tail[: end.start()] if end else tail)
        rest = tail[end.end():].strip() if end else ""
        items = [re.sub(r"(?i)[\s,;.]*\band\s*$", "", re.sub(r"^[\s,.:;-]+|[\s,.;]+$", "", it)) for it in items]
        # Only clear lists: markers said as their own words ("one, milk") with a
        # lead-in, or "first, ... second, ...", or a lead-in that states the count.
        marked = all(re.match(r"\s*[,.:]", text[mk[1]:]) for mk in run)
        lead_in = bool(re.search(LIST_NOUNS, pre, re.I)) or pre.endswith(":")
        stated = re.search(rf"(?i)\b({'|'.join(NUMBERS)}|\d+)\s+(?:\w+\s+)?{LIST_NOUNS}", pre)
        count_ok = False
        if stated:
            n = stated.group(1).lower()
            if (NUMBERS.get(n) or int(n)) != len(run):
                unsure = True  # "four things" but three items
                continue
            count_ok = True
        clear = (marked and (lead_in or family is ORDINALS)) or (lead_in and count_ok)
        # "one is good, two is bad" / "number one priority is...": the number is
        # part of the sentence, not a marker.
        sentence_like = any(re.match(r"(?i)(?:is|are|was|were|has|have|had|will|would|can|could|"
                                     r"should|does|do|did|of|and|or|priority|team|teams)\b", it)
                            for it in items)
        if not clear or sentence_like or not all(0 < len(it.split()) <= 15 for it in items):
            unsure = True
            continue
        lines = [f"{i}. {it[0].upper()}{it[1:]}" for i, it in enumerate(items, 1)]
        out = (re.sub(r"[\s,.;:]+$", "", pre) + ":\n" if pre else "") + "\n".join(lines)
        return out + ("\n\n" + rest if rest else ""), "done"
    return text, "unsure" if unsure else "none"


def _tidy(text):
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+([.,!?;:])", r"\1", text)
    text = re.sub(r"([.,!?;:])(?=[A-Za-z])", r"\1 ", text)
    text = re.sub(r",\s*([.!?])", r"\1", text)
    text = re.sub(r"([.!?])[.,]+", r"\1", text)
    text = re.sub(r"([.!?,;:])(?:\s*\1)+", r"\1", text)  # "Friday? ?" -> "Friday?"
    text = re.sub(r"^[\s,.;:]+", "", text)
    text = re.sub(r"(?m)^[ \t,]+", "", text)
    # Capitalize the start of the text, each line, and each sentence.
    text = re.sub(r"(^|[.!?]\s+|\n)([a-z])", lambda m: m.group(1) + m.group(2).upper(), text)
    text = re.sub(r"\bi\b", "I", text)
    text = text.strip()
    last = text.rsplit("\n", 1)[-1]
    if (text and text[-1] not in ".!?:" and len(text.split()) > 2
            and not re.match(r"(?i)^(hey|hi|hello|dear)\b", last) and not re.match(r"\d+\. ", last)):
        text += "."
    return text


def clean(text):
    """Return (cleaned_text, flags). Flags mean: send to Claude instead."""
    flags = []
    # A word not in the dictionary is often a misheard word that only Claude
    # can repair from context.
    if unknown_words(text):
        flags.append("unknown-word")
    out = _remove_hesitations(text)
    out = _remove_stutters(out)
    out, ok = _apply_cuts(out)
    if not ok:
        flags.append("ambiguous-cut")
    out, ok = _apply_layout(out)
    if not ok:
        flags.append("ambiguous-layout")
    out = _spoken_punctuation(out)
    out = _times(out)
    out = _self_corrections(out)
    out = _discourse_fillers(out)
    out, state = _lists(out)
    if state == "unsure":
        flags.append("list")
    out = _tidy(out)
    flags += _leftover_flags(out)
    if not out:
        flags.append("empty")
    return out, flags
