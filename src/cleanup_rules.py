"""Instant, deterministic dictation cleanup.

`clean(text)` returns (cleaned_text, flags). An empty flag list means the rules
fully handled the dictation and Claude is not needed. Any flag means Claude
should clean the original text instead. The returned text is then still safe to
paste: only the certain fixes are in it, and anything ambiguous is as spoken.

The rules handle what can be done safely without understanding the meaning:
hesitations, stutters, "cut that", "new line"/"new paragraph", spoken
punctuation, times, simple self-corrections ("3 pm, actually 4 pm"), filler
asides (", you know,"), and counted lists with a clear lead-in. Anything left
that needs judgment is flagged: other corrections, other fillers, ambiguous
commands or lists, and words not in the dictionary.
Length alone never sends a dictation to Claude.

Run as a command, it reads the text from stdin and prints {"text", "flags"}.
"""
import itertools
import json
import os
import re
import sys

# --- Words -----------------------------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))
SYSTEM_WORDS_FILE = "/usr/share/dict/words"
BASE_WORDS_FILE = os.path.join(HERE, "base-words.txt")    # ships with Open Mic
KNOWN_WORDS_FILE = os.path.join(HERE, "known-words.txt")  # your additions


def _read_words(path):
    """Every word in a list. "#" starts a comment. A missing list is empty."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            text = f.read()
    except OSError:
        return set()
    if "\ufffd" in text:
        print(f"{os.path.basename(path)} is not saved as UTF-8: some words in it are not used",
              file=sys.stderr, flush=True)
    return {w.lower() for line in text.splitlines() for w in re.findall(r"[A-Za-z']+", line.split("#")[0])}


def _stamps():
    """Changes whenever one of the two editable lists is added, saved or removed."""
    stamps = []
    for path in (BASE_WORDS_FILE, KNOWN_WORDS_FILE):
        try:
            stamps.append(os.stat(path).st_mtime_ns)
        except OSError:
            stamps.append(None)
    return stamps


def _load_words():
    return SYSTEM_WORDS | _read_words(BASE_WORDS_FILE) | _read_words(KNOWN_WORDS_FILE)


SYSTEM_WORDS = _read_words(SYSTEM_WORDS_FILE)
_loaded = _stamps()
DICTIONARY = _load_words()
EXTRA_KNOWN = set()  # filled by the service from Hex's vocabulary


def refresh_words():
    """Reload the word lists if one changed. Returns True when it did."""
    global DICTIONARY, _loaded
    stamps = _stamps()
    if stamps == _loaded:
        return False
    # One assignment: other threads read DICTIONARY while this runs.
    DICTIONARY = _load_words()
    _loaded = stamps
    return True


SUFFIXES = (("n't", ""), ("'s", ""), ("'re", ""), ("'ll", ""), ("'ve", ""), ("'d", ""), ("'m", ""),
            ("ies", "y"), ("ied", "y"), ("es", ""), ("s", ""), ("ed", ""), ("ed", "e"),
            ("ing", ""), ("ing", "e"), ("ly", ""), ("er", ""), ("er", "e"), ("ers", ""), ("ers", "e"),
            ("est", ""), ("est", "e"),
            ("ier", "y"), ("iest", "y"), ("ily", "y"), ("iness", "y"), ("ness", ""),
            ("ment", ""), ("ments", ""), ("able", ""), ("able", "e"), ("ally", "al"))
# Spoken sounds that carry meaning ("mhm" is a yes) and are spelled correctly.
SOUNDS = {"mhm", "hmm", "huh"}


def is_known(word):
    w = word.lower().strip("'")
    if len(w) <= 2 or w in DICTIONARY or w in EXTRA_KNOWN or w in SOUNDS:
        return True
    if word.isupper():  # acronyms: API, GCP
        return True
    for suf, rep in SUFFIXES:
        if w.endswith(suf):
            stem = w[: -len(suf)] + rep
            if stem in DICTIONARY or stem in EXTRA_KNOWN:
                return True
            # doubled consonant: "dropping" -> "drop", "biggest" -> "big"
            if (suf in ("ing", "ed", "er", "ers", "est") and len(stem) > 2 and stem[-1] == stem[-2]
                    and stem[:-1] in DICTIONARY):
                return True
    return False


def unknown_words(text):
    return [w for w in re.findall(r"[A-Za-z][A-Za-z']*", text) if not is_known(w)]


# --- Shared helpers --------------------------------------------------------

# Private characters a rule leaves where it changed something. _settle turns
# them into correct spacing, punctuation and capitals, and touches nothing else.
EDIT = "\ue000"   # something was removed here
START = "\ue001"  # a new sentence starts here
MARKERS = re.compile("[\ue000-\ue003]")

NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
}
NUMBER_WORDS = set(NUMBERS) | {
    "zero", "oh", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
    "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred",
    "thousand", "million", "billion", "point"}
DAYS = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
MONTHS = "january|february|march|april|june|july|august|september|october|november|december"

ARTICLES = {"a", "an", "the", "this", "that", "each", "every", "one", "same", "per"}
POSSESSIVES = {"my", "your", "his", "her", "its", "our", "their"}
SUBJECTS = {"i", "we", "you", "they", "he", "she", "it"}
LOOK_BACK = 200  # rules that look at the words before a match read this far


def _prev_word(s):
    m = re.search(r"([A-Za-z']+)[^A-Za-z']*$", s[-60:])
    return m.group(1).lower() if m else ""


def _prev_token(s):
    """Like _prev_word, but a number counts too."""
    m = re.search(r"([\w']+)[^\w']*$", s[-60:])
    return m.group(1).lower() if m else ""


def _next_word(s):
    m = re.match(r"[^A-Za-z0-9]*([\w']+)", s[:60])
    return m.group(1).lower() if m else ""


def _sentence_words(after):
    """The words up to the next sentence end, in small letters."""
    return [w.lower() for w in re.findall(r"[\w']+", re.split(r"[.!?](?:\s|$)|\n", after)[0])]


def _is_number(token):
    return token in NUMBER_WORDS or token[:1].isdigit()


def _clause(before):
    """What was said since the last sentence end."""
    return re.split(r"[.!?]\s|\n", before[-LOOK_BACK:])[-1]


def _capitalize(text, i):
    """Capital letter at i, unless a name or file starts there ("iPhone", "setup.py")."""
    if not text[i:i + 1].islower() or re.match(r"\w*(?:[A-Z0-9_@/\\=(]|[.:]\w)", text[i:i + 60]):
        return text
    return text[:i] + text[i].upper() + text[i + 1:]


TITLES = {"Dr", "Mr", "Mrs", "Ms", "Prof", "Sen", "Gov", "Rep", "Pres", "Lt"}
# Only with a capital: "he sat." ends a sentence, "Sat. 5 June" does not.
SHORT_DATES = {"Jan", "Feb", "Mar", "Apr", "Jun", "Jul", "Aug", "Sep", "Sept", "Oct", "Nov", "Dec",
               "Mon", "Tue", "Tues", "Wed", "Weds", "Thu", "Thur", "Thurs", "Fri", "Sat", "Sun"}
ABBREVIATIONS = {"st", "vs", "etc", "inc", "ltd", "co", "corp", "jr", "sr", "approx", "dept", "est", "ft", "col", "maj",
                 "max", "min", "fig", "vol", "sec", "gen", "sgt", "capt", "rev", "hon", "ave", "blvd", "rd",
                 "sq", "tel", "ext", "misc", "incl", "esp", "resp", "lb", "lbs", "oz", "hr", "hrs", "mins"}


def _full_stop(text, i):
    """Is the full stop at text[i] the end of a sentence? "yes", "no" ("Dr. Smith")
    or "maybe" ("plan B. Call", "the U.S. team", "wait... what")."""
    m = re.search(r"([A-Za-z.]+)$", text[max(0, i - 20):i])
    word = m.group(1) if m else ""
    if word in TITLES:
        return "no"
    if (word.lower() == "no" or word in SHORT_DATES) and re.match(r"\s+\d", text[i + 1:i + 4]):
        return "no"
    if (len(word) == 1 and word != "I") or "." in word or word.lower() in ABBREVIATIONS or word in SHORT_DATES:
        return "maybe"
    return "yes"


# A quote mark with a space or nothing before it.
OPENING_QUOTE = r"(?:(?<!\S)[\"\u201c])"


def _settle(text):
    """Repair the spacing, punctuation and capitals where a rule left a marker."""
    if not MARKERS.search(text):
        return text
    out, pos, capital = [], 0, False

    def add(part):
        if part:
            out.append(_capitalize(part, 0) if capital else part)

    for m in re.finditer(rf"[ ,.;:!?\n{EDIT}{START}]+", text):
        run = m.group(0)
        if EDIT not in run and START not in run:
            continue
        add(text[pos:m.start()])
        pos = m.end()
        sentence = START in run
        run = MARKERS.sub("", run)
        following = text[pos:pos + 1]
        # The dot of ".5" or ".py" belongs to the next word.
        dot = "." if (following.isalnum() and run.endswith(".") and (len(run) < 2 or run[-2] in " \n")) else ""
        run = run[: len(run) - len(dot)]
        head, newline, _ = run.partition("\n")
        breaks = "\n" * min(run.count("\n"), 2) if newline else ""
        dots = re.search(r"[.!?]*\.\.\.[.!?]*", head)
        if dots:  # "thinking... um... maybe" keeps one of the two
            mark = dots.group(0)
        else:
            strong = re.search(r"[!?]+", head)
            mark = strong.group(0) if strong else next((c for c in ".;:," if c in head), "")
        if m.start() == 0:
            mark, breaks, sentence = "", "", True
        if mark == "." and not sentence:
            sentence = _full_stop(text, m.start()) == "yes"
        gap = breaks or (" " if following and m.start() and (" " in run or dot) else "")
        if not mark and re.search(OPENING_QUOTE + r"$|[(\[]$", text[max(0, m.start() - 2):m.start()]):
            gap = ""
        out.append(mark + gap + dot)
        capital = not dot and (sentence or bool(breaks) or mark[:1] in ("!", "?"))
    add(text[pos:])
    return "".join(out)


def _squeeze(text):
    """Single spaces, at most one blank line. Keeps every later pattern fast."""
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# --- Fillers between commas ------------------------------------------------

# Nobody ends a clause on these words, so commas around a filler that follows
# them belong to the filler: "the, um, report" -> "the report".
NEVER_ENDS = ({"a", "an", "the", "my", "your", "our", "their", "and", "or", "but", "of", "from", "at",
               "if", "because", "very", "every", "per", "i", "we", "they", "he", "she"}
              | {s + c for s in ("i", "we", "you", "they", "he", "she", "it", "that", "there", "let", "who", "what")
                 for c in ("'m", "'re", "'s", "'ll", "'ve", "'d")})
# These can end a clause ("if you can, um, call me"), but usually do not.
SELDOM_ENDS = {"is", "are", "was", "were", "be", "been", "am", "can", "could", "should", "would", "will",
               "might", "must", "may", "have", "has", "had", "do", "does", "did", "don't", "didn't",
               "doesn't", "just", "can't", "won't", "couldn't", "wouldn't", "shouldn't", "isn't", "aren't",
               "wasn't", "weren't", "haven't", "hasn't", "hadn't"}
# These end a clause as often as not: "Can you, um, open it", but "I love you, um, see you later".
OBJECTS = {"you", "it", "that", "not"}
# Before a noun ("this, um, file"), or standing for one ("check this, um, then call me").
BEFORE_A_NOUN = {"this", "these", "those", "each", "one", "same", "another"}
# What follows these can be a clause of its own: "I told you, um, it broke".
BELIEFS = {"think", "thought", "hope", "know", "guess", "believe", "say", "said", "says", "sure", "wish", "mean",
           "bet", "suppose", "feel", "heard", "told"}
# "Help you, um, write it": the verb after the pronoun belongs to it.
VERB_AFTER = {"help", "helps", "make", "makes", "made", "see", "saw", "watch", "hear", "have", "had", "want", "need"}
# "Make it, um, bigger": one word completes these.
WORD_AFTER = {"make", "makes", "made", "making", "keep", "keeps", "kept", "keeping", "get", "gets", "got", "getting",
              "turn", "leave", "left", "want", "need", "like", "call", "find", "found", "set"}
GIVES = {"give", "gave", "send", "sent", "show", "showed", "get", "got", "buy", "bought", "bring", "offer", "owe",
         "pay", "ask", "teach", "lend"}
# "It, um, works" and "Can you, uh, open it": the pronoun belongs to what
# follows. Not "Do that, um, call Sam".
SUBJECT_FIRST = re.compile(r"(?i)(?:^|, ?|\b(?:and|but|so|or|then|well|okay|maybe|now|because|if|whether|"
                           r"unless|although|while|that) )"
                           r"(?:(?:what|when|where|who|why|how) )?(?:(?:do|have)(?:n't)? (?=you$)|(?:does|did|is|are|was|"
                           r"were|has|had|can|could|will|would|should|may|might|must)(?:n't)? |can't |won't )?"
                           r"(?:you|it|that|this|these|those|each|another)$")
COMPLETE_QUESTION = re.compile(r"(?i)\b(?:what|when|where|who|why|how) (?:is|are|was|were) (?:you|it|that|this|these|those)$")
ASKS = re.compile(r"(?i)\b(?:what|when|where|who|which|how)\b")
# "I sent it to you, um, by the way, ...": these open the next clause.
OPENING_PHRASE = re.compile(r"(?i)(?:by the way|from now on|in the meantime|to be honest|with that said)\b")
# "I saw that, um, yesterday.": the time word belongs to the same clause.
TIME_TO_END = re.compile(r"(?i)[ ,]*(?:yesterday|today|tomorrow|tonight|now|again|(?:last|next|this) \w+)\s*(?:[.!?]|$)")
WITH_AN_OBJECT = re.compile(r"[ ,]*\w+ (?:[A-Z]|(?:the|a|an|my|our|your|me|him|her|them|us|it|this)\b)")
CUT_VERBS = r"cut|scratch|delete|strike|remove|forget"
LAST_PART = (r"(?:(?:the|that|my) )?(?:last|previous) (?:(?:two|three|four|five|six|few|couple of|\d{1,2}) )?"
             r"(?:sentence|line|part|bit|word|paragraph|thing|one|point|item)s?")
PREPOSITIONS = {"to", "in", "on", "for", "with", "by"}
MORE_PREPOSITIONS = PREPOSITIONS | {"at", "from", "of", "into", "onto", "over", "about", "as", "through", "before",
                                    "after", "until", "off", "back", "up", "down", "out", "away"}
# With one of these earlier in the clause, the comma may be the speaker's own.
OPENS_CLAUSE = re.compile(r"(?i)\b(?:if|when|whenever|unless|until|as|once|while|before|after|since|than|"
                          r"what|whatever|who|whoever|where|wherever|how|which|here|there|yes|no|so)\b")


def _filler_gap(before, after):
    """What stays where a filler between commas goes: "" (nothing), "," or None
    when only the meaning can tell."""
    word, following = _prev_token(before), _next_word(after)
    said = before[-60:].rstrip(" ,")
    if re.fullmatch(rf"(?i){CUT_VERBS}|scrap|undo|ignore|disregard", word) and re.match(r"(?i)[ ,]*(?:that|the last)\b", after) or any(
            m.start() < len(said) < m.end() for command in (CUT_COMMAND, CUT_THE_LAST, UNDO_THAT)
            for m in command.finditer(f"{said} {after[:60].lstrip(' ,')}")):
        return ""  # "scratch, uh, that" is still the command
    if not re.search(r"[\w'][ ,]*$", before[-60:]):
        return ","
    if word in BEFORE_A_NOUN | OBJECTS and TIME_TO_END.match(after):
        return ""
    if _counts(word, before, after):
        return ","
    if word in BEFORE_A_NOUN or _is_number(word):
        return _gap_before_a_noun(word, _clause(before), after)
    if word in NEVER_ENDS:
        # "Where are you from, um, I'm from Rome."
        return None if word in ("of", "from", "at") and ASKS.search(_clause(before)) else ""
    if word in WH_WORDS:  # "What, um, happened?", but "I don't know why, um, call Sam"
        return "" if following in AUXILIARIES or _clause(before).strip(" ,").lower() == word else None
    if word in PREPOSITIONS:
        return None
    clause = _clause(before).rstrip(" ,")
    if SUBJECT_FIRST.search(clause):
        return _gap_after_a_question(clause, after)
    if word in SELDOM_ENDS | OBJECTS:
        if OPENS_CLAUSE.search(clause):
            return None
        ahead = _sentence_words(after) + ["", ""]
        if word in SELDOM_ENDS:
            return _gap_after_helper(word, _sentence_words(clause), ahead, after)
        if word == "not":
            return _gap_after_not(_sentence_words(clause), ahead, after)
        return _gap_after_object(word, _sentence_words(clause), ahead, after)
    return ","


def _counts(word, before, after):
    """"One, um, call the bank, two, uh, pay rent": the number counts the items."""
    if word not in NUMBERS or not re.search(r"(?:^|[,.;:\n]) ?\w+[ ,]*$", before[-LOOK_BACK:]):
        return False
    order = list(NUMBERS)
    i = order.index(word)
    # "Yes, two, um, coffees, three teas" counts things.
    comma = "" if _next_word(after) in IMPERATIVES | DETERMINERS | SUBJECTS | {"a", "an"} else ","
    return bool(i + 1 < len(order) and re.search(rf"(?i)[,.;:] (?:and )?{order[i + 1]}\b{comma}", after[:LOOK_BACK])
                or i and re.search(rf"(?i)(?:^|[,.;:]) ?{order[i - 1]},? [^.]*[,.;:] ?\w+[ ,]*$", before[-LOOK_BACK:]))


def _gap_after_a_question(clause, after):
    """"What do you, um, think" goes on. "How are you, um, did you get it" is complete."""
    ahead = _sentence_words(after) + ["", ""]
    following, second = ahead[:2]
    if not COMPLETE_QUESTION.search(clause):
        # "Can you, um, Tom is waiting.", "Can you, um, we need this today."
        return None if (_starts_with_a_name(after) and second in VERBS | PAST
                        or following.split("'")[0] in SUBJECTS and _prev_word(clause) in ("you", "it")) else ""
    if following in MORE_PREPOSITIONS:
        return _gap_before_preposition(ahead)
    if following.split("'")[0] in SUBJECTS:
        return "," if _prev_word(clause) == "you" else None  # "What is it, um, you want?"
    if following in ("when", "so", "ok", "okay") and re.search(r"(?i)\bhow are you$", clause.rstrip(" ,")):
        return None  # "How are you, um, so sorry about yesterday."
    if following == "when" and second in SUBJECTS:  # "Where were you, um, when I called?"
        return ""
    if following in ("so", "ok", "okay") and re.search(r"(?i)\b(?:why|how) \w+ \w+$", clause):  # "Why is it, um, so slow?"
        return "," if second.split("'")[0] in SUBJECTS | QUESTION_STARTS | IMPERATIVES | DETERMINERS | {"let"} else ""
    if following in QUESTION_STARTS | REMARKS:
        return ","
    if following in IMPERATIVES or not second and _starts_with_a_name(after):
        return None
    if _prev_word(clause) in ("that", "this", "these", "those"):  # "Where is that, um, file?"
        return None if following in DETERMINERS | {"a", "an"} or _starts_with_a_name(after) else ""
    asked = re.match(r"[^.!?\n]*\?", after)
    if following == "not":  # "Why is it, um, not working?"
        return "" if asked else None
    if following in ("checking", "calling", "writing", "reaching", "following", "wondering", "texting", "asking") and not asked:
        return None  # "How are you, um, checking in about the invoice."
    # "How are you, um, feeling?", but "How are you, um, good to see you."
    return "" if not second or following in ("still", "all", "both", "right", "free", "ready", "available", "busy", "able", "sure", "now") or re.search(r"[^e](?:ing|ed)$", following) else None


def _gap_before_a_noun(word, clause, after):
    """"this, um, file" and "5, um, people" lose the comma, "check this, um, I think" does not."""
    clause = clause.rstrip(" ,")
    said, ahead = [""] + _sentence_words(clause), _sentence_words(after) + ["", ""]
    prev, following, second = said[-2] if len(said) > 1 else "", ahead[0], ahead[1]
    if following in VERBS:  # "This, uh, works"
        return "" if SUBJECT_FIRST.search(clause) else None
    if following in IMPERATIVES | {"see", "just"} or _starts_with_a_name(after):
        return None  # "this, um, order"
    if word in ("another", "these", "those") and _is_number(following):
        return None  # "another, um, five minutes"
    if (opens_clause(following) or following in REMARKS | {"a", "an"} or VALUE_WORD.fullmatch(following)):
        return ","
    if following in MORE_PREPOSITIONS:
        return _gap_before_preposition(ahead)
    plural = following == "people" or bool(re.search(r"[^siu]s$", following))
    if word in BEFORE_A_NOUN:
        # "Check this, um, files are missing", "check this, um, file is missing".
        if plural and word in ("this", "each", "one", "another"):
            return None
        return None if second in VERBS and prev not in BELIEFS and not SUBJECT_FIRST.search(clause) else ""
    if re.fullmatch(r"(?:second|minute|hour|day|week|month|year|dollar|euro|pound)s", following):
        return ""
    # "At 5, um, people left", "in room 12, um, lights are off": the number stands alone.
    if not plural or prev in NUMBER_ALONE_AFTER | LABELS:
        return None
    return "" if NOUN_ENDS.match(after) else None


def _gap_before_preposition(ahead):
    """"Put it, um, on the list", but "don't delete it, um, after the call we archive it"."""
    if OPENING_PHRASE.match(" ".join(ahead)):
        return ","
    phrase = list(itertools.takewhile(lambda w: w not in STARTS_A_PART, ahead[2:]))
    for word, following in zip(phrase, phrase[1:] + [""]):
        subject = word.split("'")[0]
        # "in Chrome it works", but "work on it"
        if subject in SUBJECTS - {"it"} or subject == "it" and (word != "it" or following and following not in MORE_PREPOSITIONS):
            return None
        if word in ("just", "please", "let's"):  # "for now just leave it"
            return None
    return ""


def _gap_after_helper(word, said, ahead, after):
    """"I can't, um, remember", but "I can't, um, the shop was closed". `said` and
    `ahead` are the words on both sides."""
    negated = word == "not" or word.endswith("n't")
    helper = said[-2] if word == "not" and len(said) > 1 else word
    be = bool(re.fullmatch(r"(?:is|are|was|were)(?:n't)?|be|been|am|.*'(?:s|m|re)", helper))
    following, second = ahead[:2]
    if following.split("'")[0] in SUBJECTS:
        # "Can, um, you open it?"
        return "" if all(w in OPENERS | {"and", "but"} for w in said[:-1]) and following in SUBJECTS else ","
    if following in WH_WORDS:  # "isn't, um, what I meant", "didn't, um, what do you think?"
        if second in AUXILIARIES | {"about"}:
            return None if be else ","
        if be:
            return ""
    elif following in QUESTION_STARTS and second in SUBJECTS - {"it"}:
        return ","
    if not negated and not be and helper not in MODALS:
        return ""
    # "I can't, um, kids are asleep", "I can't, um, tomorrow we leave".
    if following in ("please", "let's", "sorry", "thanks", "thank"):
        return ","
    if be and (following in ("too", "still") or following in ("just", "only") and second in DETERMINERS | {"a", "an"}
               and not re.match(r"[ ,]*just an? (?:second|sec|moment|minute)\b", after)):
        return ""  # "It's not, um, just the money."
    if negated and following in ("too", "still", "just", "only"):  # "I wouldn't, um, too risky", "I can't, um, just send it"
        return None
    if following == "maybe":
        return "," if second in ("later", "another", "next") or second in NO_BARE_VERB or VALUE_WORD.fullmatch(second) else ""
    if second in FINITE or VALUE_WORD.fullmatch(following) and second in SUBJECTS:
        return ","
    if be:
        if negated and _starts_with_a_name(after) and second:  # "It wasn't, um, Dana did it."
            return None
        if following in MORE_PREPOSITIONS and ahead[2] in SUBJECTS:
            return None
        says = has_verb(ahead) if following in DETERMINERS | PEOPLE | {"a", "an"} else full_clause(
            after.lstrip(" ,"))
        return "," if says else ""
    if following in PEOPLE and all(w in OPENERS for w in said[:-1]):  # "Can, um, everyone hear me?"
        return ""
    if following in NO_BARE_VERB or following == "let" and second in ("me", "us") or re.search(r"[^siu]s$", following):
        return ","
    return None if _starts_with_a_name(after) else ""


def _gap_after_not(said, ahead, after):
    """"I'm not, uh, sure", but "certainly not, um, call the police"."""
    prev = said[-2] if len(said) > 1 else ""
    if not prev or prev in AUXILIARIES | {"why", "rather", "better", "to"} or "'" in prev:
        return _gap_after_helper("not", said, ahead, after)
    if ahead[0] in MORE_PREPOSITIONS:
        return ""
    return "," if len(said) < 4 and ahead[0] in IMPERATIVES or ahead[0] in REMARKS else None


def _gap_after_object(word, said, ahead, after):
    """After "you", "it" or "that": does the clause go on, or does a new one start?"""
    prev = said[-2] if len(said) > 1 else ""
    following, second = ahead[:2]
    if following in MORE_PREPOSITIONS:
        return _gap_before_preposition(ahead)
    if re.match(r"[ ,]*so (?:much|many)\b", after):
        return ""
    if following in WH_WORDS | {"there", "here"} and second in AUXILIARIES | {"about"}:
        return ","
    if following in WH_WORDS:
        return None if "?" in after else ""
    if following in ("and", "or", "if", "because", "there", "here", "too", "again", "instead"):
        return ""
    if prev in BELIEFS | {"tell", "check", "ensure", "remember", "see"}:
        return None
    # "We decided that, um, open offices are bad": "that" may join two clauses.
    # "Take that, um, book": the next word may also be its noun.
    if word == "that" and prev not in ("do", "does", "did", "done", "doing") and not (
            following in IMPERATIVES and WITH_AN_OBJECT.match(after)
            and all(w in ("don't", "never", "please", "just") for w in said[:-2])):
        return None
    if following.split("'")[0] in SUBJECTS or following in REMARKS or re.match(
            r"(?:that|there|here|what|let)'", following):
        return ","
    if following in QUESTION_STARTS and second in SUBJECTS - {"it"} or (
            VALUE_WORD.fullmatch(following) and second in SUBJECTS):
        return ","
    if prev == "let":
        return ""
    if following in DETERMINERS | {"a", "an"}:
        if has_verb(ahead):
            return ","
        return "" if word == "you" and prev in GIVES else None
    if prev in WORD_AFTER and WORD_ENDS_IT.match(after):
        return ""
    if following in IMPERATIVES | {"see"} and prev not in VERB_AFTER:
        return ","
    return None


# --- Hesitations -----------------------------------------------------------

# "um", "uh", "uhm", "erm", "hmm" and longer spellings. Capitals such as UM or
# ER are names, so only the first letter may be one.
ALWAYS = r"(?:[Uu]+m+|[Uu]+h+m*|[Ee]r+m+|[Hh]m+)"
# Also words or units in some places: "the ER", "5 mm", "5 Ah".
GUARDED = r"(?:[Ee]r|[Aa]+h+|[Mm]m+)"
# Not inside something typed as one piece: "hh:mm", "new(er)", "Se,Ah,Al".
_HESITATION = rf"(?<![\w'./@:,-])(?<!\w\()(?:{ALWAYS}|{GUARDED})(?![\w'/@]|[.,&]\w|-\S)"
HESITATIONS = re.compile(
    # "uh huh" and "mm hmm" mean yes, "uh oh" is an exclamation.
    r"(?P<keep>(?<![\w'-])(?:[Uu]h[ -]?huh|[Uu]h[ -]?oh|[Mm]m+[ -]?[Hh]+m+)(?![\w'-]))"
    rf"|(?P<drop>{_HESITATION}(?:[ ,]+(?![Uu]h[ -](?:huh|oh)\b){_HESITATION})*)")
# "The word um", "remove um": talking about the sound itself.
NAMES_A_WORD = re.compile(r"(?i)\b(?:words?|fillers?|remove|removes|delete|deletes|strip|called|spelled|"
                          r"keeps?|contains?) $")
# "You say um a lot", but "she said um she would come".
SAYS = re.compile(r"(?i)\b(?:saying|says?|said|hears?|writes?|wrote|types?|typed) $")
# A noun has to follow these, so with a preposition, a verb or the end after it
# the sound is that noun: "there is um in the title", "the um is annoying".
NEEDS_A_NOUN = re.compile(r"(?i)\b(?:a|an|the|my|your|his|her|its|our|their|this|every|another|there(?:'s| is| was)|"
                          r"uses?|used|using|leaves?|left|leaving|finds?|found|sees?|saw|prints?|shows?|inserts?|adds?|"
                          r"drops?|ignores?|skips?|detects?|replaces?) $")
SOUND_IS_THE_NOUN = re.compile(r"(?i) (?:in|at|as|from|with|is|was|before|after|there|here)\b|[.?!]?$|[.?!]\s")
A_GUESS = re.compile(r"(?i)(?:\b(?:would|let's)|'d) say $")  # "I'd say um ten people"
NAMED_AFTER = re.compile(rf"(?i) (?:(?:and|or) {_HESITATION}|(?:is )?an? (?:real )?(?:word|filler|sound)"
                         r"(?=[ ,]*(?:[.?!]|$)))| is an? (?:real )?(?:word|filler|sound)\b")
UNITS = r"(?:cm|km|nm|inch|inches|metres?|meters?|millimet(?:re|er)s?|centimet(?:re|er)s?)"


def _names_the_sound(before, after):
    if SAYS.search(before) and not A_GUESS.search(before):
        return not (full_clause(after) or _next_word(after).split("'")[0] in SUBJECTS)
    return bool(NAMES_A_WORD.search(before) or NAMED_AFTER.match(after)
                or NEEDS_A_NOUN.search(before) and SOUND_IS_THE_NOUN.match(after))


def _keep_guarded(word, before, after, text):
    """Is this "er", "ah" or "mm" a word? Returns "keep", "unsure" or None."""
    prev, following = _prev_token(before), _next_word(after)
    commas = before.rstrip().endswith(",") and after.lstrip().startswith(",")
    starts = not before.strip() or before.rstrip()[-1] in ".!?\n"
    if word.lower().startswith("mm"):
        if starts:
            unit = re.fullmatch(UNITS + "|is|are|of|to|per|and|or", following)
            return "keep" if unit else None
        if _is_number(prev) or re.search(rf"(?i)\d|\b{UNITS}\b", text) or prev in ARTICLES | {"to", "in", "or"}:
            return "keep"
        # "The units are mm": a filler has a comma or a sentence end beside it.
        return "unsure" if len(word) == 2 and not before.rstrip().endswith(",") and after[:1] != "," else None
    if commas:
        return "unsure" if following in ("or", "and") else None
    if _is_number(prev) and not starts:
        return "keep"
    return "unsure" if prev in ARTICLES | {"to", "in"} and not starts else None


def _remove_hesitations(text):
    """"Um, so" / "so, uh, the" / "uh the": drop the filler and its commas."""
    out, pos, sure = [], 0, True
    for m in HESITATIONS.finditer(text):
        if m.group("keep"):
            continue
        # Only what is already cleaned counts as "before".
        before = ("".join(out[-6:]) + text[pos:m.start()])[-LOOK_BACK:]
        before = re.sub(f" *[{EDIT}{START}] *", " ", before).lstrip(" ")
        after = text[m.end():m.end() + 60]
        # "Uh uh, don't do that" is a no.
        if re.fullmatch(r"[Uu]h uh", m.group(0)) and re.search(r"(?:^|[.!?\n])\s*$", before):
            sure = False
            continue
        quoted = before[-1:] in ('"', "\u201c")
        if quoted and re.match(r'[ .,!?…]*["\u201d]', after):
            continue
        if _names_the_sound(before, after):
            sure = False
            break  # "remove um and uh": the next ones are named as well
        if re.fullmatch(GUARDED, m.group(0)):
            verdict = _keep_guarded(m.group(0), before, after, text)
            if verdict:
                sure = sure and verdict == "keep"
                continue
        chunk = text[pos:m.start()]
        pos = m.end()
        if re.search(r"[A-Za-z0-9%][ ]*,?[ ]*$", before) and ("," in before[-2:] or re.match(r" ?,", after)):
            gap = _filler_gap(before, after)
            sure = sure and gap is not None
            comma = "" if gap == "" else ","
            out += [chunk.rstrip(" ,"), comma + " " + EDIT + " "]
            pos += len(re.match(r"[ ,]*", text[pos:pos + 60]).group(0))
        else:
            out += [chunk, EDIT]
            if not re.search(r"\w[ ]*$", before):  # opens a sentence: its comma goes too
                dash = "[ ,]*(?:[-–—]+(?= ))?" if re.search(r"[-–—] ?$", before) else "[ ,]*"
                pos += len(re.match(dash, text[pos:pos + 60]).group(0))
                out.append(START if quoted and m.group(0)[0].isupper() else " ")
    out.append(text[pos:])
    return "".join(out), sure


# --- Stutters --------------------------------------------------------------

# Hardly ever doubled on purpose, so one of them goes.
STUTTERS = {"the", "an", "and", "my", "our", "your", "their", "if", "but", "can", "i", "we", "a",
            "it's", "i'll", "i'm", "that's", "we're", "we'll", "don't", "i've", "you're", "they're", "there's"}
COMMA_STUTTERS = {"the", "a", "an", "my", "and"}
# Doubled on purpose, for emphasis or because the grammar asks for it.
LEGIT_DOUBLES = {"had", "that", "very", "really", "so", "no", "bye", "ha", "knock", "yes", "yeah", "well",
                 "long", "many", "much", "far", "way", "hey", "please", "blah", "hear", "there", "now",
                 "okay", "ok"} | NUMBER_WORDS
# "option A a few times", "Phase I I think": a letter that names something.
LABELS = {"option", "plan", "vitamin", "grade", "type", "group", "section", "point", "part", "column", "row",
          "team", "class", "variant", "model", "version", "letter", "exhibit", "appendix", "phase", "war",
          "act", "chapter", "volume", "level", "stage", "tier", "category", "schedule", "series"}
AUXILIARIES = {"do", "does", "did", "am", "are", "is", "was", "were", "have", "has", "had", "can", "could",
               "will", "would", "should", "shall", "may", "might", "must", "than", "as"}
LONE_ARTICLES = {"a", "an", "the", "my", "our", "your", "their"}  # two in a row are a restart
WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)*")
GAPS = {" ", ",", ", ", " ,", " , "}


def _ends_on_subject(before):
    """"So do I", "you and I": here "I" or "we" ends the clause."""
    words = re.findall(r"[A-Za-z']+|[^A-Za-z' ]", before[-60:])
    last = words[-1].lower() if words else ""
    if last == "and" and len(words) > 1:  # "Sam and I", "my wife and I"
        return (words[-2].lower() in SUBJECTS | {"him", "her", "them"} or words[-2][0].isupper()
                or any(w.lower() in POSSESSIVES | {"the"} for w in words[-4:-2]))
    return last in AUXILIARIES or last in LABELS


def _collapse(word, last, comma, before, after):
    """Is this doubled word plainly a stutter?"""
    low = word.lower()
    start = not before.strip() or before.rstrip()[-1] in ",.!?;:\n"
    # "Will will", "The The": two words. "The the" and "I I" can be a stutter.
    if last != low and word != "I" and not word.startswith("I'"):
        return False
    # "Candidate A, a strong engineer": a stutter there has two small letters.
    if word == "A" and last == "a" and before.strip() and before.rstrip()[-1] not in ".!?:\n":
        return False
    if low in ("i", "a"):
        # Spelled letters: "A I I", "a a b".
        neighbours = (_prev_token(before), _next_word(after))
        if any(len(n) == 1 and n not in "ai" for n in neighbours) or neighbours[0] in LABELS | {"a", "i"}:
            return False
    if comma:
        # "My, my, what a day".
        return low in COMMA_STUTTERS and not (low == "my" and start) or low == "i" and start  # "I, I don't know"
    if low not in STUTTERS or after.lstrip().startswith(",") and low == "my":
        return False
    if low in ("i", "we"):
        return not _ends_on_subject(before)
    if low == "don't":  # "I don't don't want it", but "If you don't don't worry"
        return all(w in SUBJECTS | OPENERS | {"and", "but"} for w in _sentence_words(_clause(before)))
    if low == "can":  # "the trash can can hold", "we can can tomatoes"
        return _next_word(after) in SUBJECTS and (start or _prev_word(before) in ("so", "and", "but"))
    if low in ("and", "but", "if"):  # "the and and or operators"
        return _prev_word(before) not in ARTICLES and _next_word(after) not in ("or", "and")
    return True


def _restarts(word, following, start, after):
    """"so so what", "There there is": doubled on purpose elsewhere, but here one is too many."""
    if word == "that":
        return start and bool(following)
    if word == "so" and re.match(r" (?:much|many)\b", after):
        return False
    return (word in ("so", "there", "now") and after[:1] == " "
            and (start or following in SUBJECTS | AUXILIARIES | {"what"}))


def _remove_stutters(text):
    """Returns (text, sure). A repeat that may be meant is kept and not sure."""
    words = list(WORD.finditer(text))
    gaps = [text[a.end():b.start()] for a, b in zip(words, words[1:])]
    low = [w.group(0).lower() for w in words]
    out, pos, sure, i = [], 0, True, 0
    # "sign-in in the app": half of a longer word is not a double.
    whole = [text[w.start() - 1:w.start()] not in tuple("-./@_'\"") or w.start() == 0 for w in words]
    glued = [bool(re.match(r"[\w'/@-]|\.\w", text[w.end():w.end() + 2])) for w in words]

    while i < len(words):
        j = i
        while j + 1 < len(words) and low[j + 1] == low[i] and gaps[j] in GAPS and whole[i] and not glued[j]:
            j += 1
        before, comma = text[max(0, words[i].start() - 60):words[i].start()], "," in "".join(gaps[i:j])
        first, last = words[i].group(0), words[j].group(0)
        if j > i:
            # "ask IT, it will": two different words.
            different = first.isupper() != last.isupper() and len(first) > 1
            if glued[j]:
                sure = sure and comma
            elif low[i] in LEGIT_DOUBLES or different:
                after = text[words[j].end():words[j].end() + 60]
                start = not before.strip() or before.rstrip()[-1] in ",.!?;:\n"
                if not comma and not different and _restarts(low[i], _next_word(after), start, after):
                    sure = False
            elif len(first) == 1 and not (first in "Aa" and last == "a" or first == "I"):
                pass  # spelled letters
            elif _collapse(first, last, comma, before, text[words[j].end():words[j].end() + 60]):
                out += [text[pos:words[i].end()]]
                pos = words[j].end()
            elif not (len(first) == 1 and _spelled(low, i, j)
                      or comma and j == i + 1 and _clauses_meet(low, i, before)):
                sure = False
        # "I, I'm not sure", "we we're ready": the second start replaces the first.
        elif i + 1 < len(words) and low[i + 1].startswith(low[i] + "'") and gaps[i] in GAPS and whole[i]:
            start = not before.strip() or before.rstrip()[-1] in ",.!?;:\n"
            opens = start or _prev_word(before) in ("but", "so", "because", "well", "and")
            if low[i] in ("i", "we") and opens and not _ends_on_subject(before):
                rest = words[i + 1].group(0)
                out += [text[pos:words[i].start()], first[0] + rest[1:]]
                pos = words[i + 1].end()
                i += 1
            elif low[i] in SUBJECTS | {"that", "there"} and (start or gaps[i] == " "):
                sure = False  # "it it's". But "if you can't find it, it's" is fine.
        # "a an issue": only the second one fits what follows.
        elif low[i] == "a" and low[i + 1:i + 2] == ["an"] and gaps[i] in GAPS and whole[i] and not glued[i + 1]:
            following = _next_word(text[words[i + 1].end():words[i + 1].end() + 60])
            start = not before.strip() or before.rstrip()[-1] in ".!?:\n"
            if (first == "a" or start) and _prev_token(before) not in LABELS and following not in ("", "and", "or", "the"):
                out += [text[pos:words[i].end()] + "n"]
                pos = words[i + 1].end()
                i += 1
        elif (low[i] in LONE_ARTICLES and gaps[i:i + 1] == [" "] and words[i + 1].group(0) in LONE_ARTICLES
              and first != "A" and whole[i] and not glued[i + 1]):
            sure = False  # "the a report"
        i = max(j, i) + 1
    if _repeated_phrase(low, gaps):
        sure = False
    out.append(text[pos:])
    return "".join(out), sure


def _clauses_meet(low, i, before):
    """"If I tell you, you will be surprised": the comma ends the first clause."""
    return low[i] in SUBJECTS and bool(re.search(
        r"(?i)\b(?:if|when|whenever|once|unless|until|while|before|after|since|because|although|though)"
        r"(?: [\w']+){2,} $", _clause(before)))


def _spelled(low, i, j):
    """Is a doubled letter part of a spelled word, as in "the code is A A B"?"""
    return any(len(w) == 1 for w in low[max(0, i - 1):i] + low[j + 1:j + 2]) or low[i] == "a"


def _repeated_phrase(low, gaps):
    """"can you can you", "we need to, we need to"."""
    for size in (2, 3, 4):
        run = 0  # words in a row that equal the word `size` places before
        for k in range(size, len(low)):
            joined = gaps[k - 1] in GAPS and gaps[k - size] in GAPS
            run = run + 1 if joined and low[k] == low[k - size] else 0
            if run >= size:
                phrase = low[k - size + 1:k + 1]
                if not all(w in LEGIT_DOUBLES or len(w) == 1 for w in phrase) and len(set(phrase)) > 1:
                    return True
    return False


# --- "Cut that" ------------------------------------------------------------

CUT_COMMAND = re.compile(rf"(?i)\b({CUT_VERBS})\s+that\b")
# Said in front of a command and removed with it. Not "so", "and" or "but":
# "the budget is too high, so cut that" asks the reader.
LEAD_WORDS = (r"(?:no|oh|wait|okay|ok|actually|sorry|yeah|alright|well|oops|hang on|hold on|"
              r"you know what|never mind)")
LEAD_BEFORE_COMMAND = re.compile(rf"(?i)(?:^|(?<=[\s,])){LEAD_WORDS},?\s+$")
ONLY_LEAD_WORDS = re.compile(rf"(?i)(?:\b(?:{LEAD_WORDS}|so|and|but|yes|hi|hey|hello|dear|thanks|first|second|third|"
                             r"also|then|now|great|right)\b[\s,]*)+")
# "The launch is in March. That's wrong, scratch that.": the sentence before this one is meant.
ASIDE = re.compile(r"(?i)(?:\b(?:" + LEAD_WORDS + r"|hmm|so|and|but|on second thoughts?|i changed my mind|change of plans?|my (?:bad|fault|god)|"
                   r"i messed (?:that )?up|i take that back|try again|one more time|new sentence|let's see|where was i|"
                   r"let me (?:start over|start again|think|try again|put (?:it|that) differently)|let's|"
                   r"not (?:quite )?(?:right|true|correct))\b[\s,]*)+")
# A remark on the words holds nothing but these, and one of the second group: "That's not what I was trying to say."
REMARK_WORDS = set("""
i it that this you me my let what how s m t d ll ve re is was are were be been am do does did don doesn didn isn wasn
not no none never the a an all at in to so too very quite just really again totally completely actually here there
of for and but or like oh wait okay ok sorry yeah well oops hmm hang hold on up out have has had got get can can't
came come make makes made try trying tried want wanted going meant sentence word words thing idea part bit way
""".split())
REMARKS_ON_WORDS = set("""
mean meant say saying said sound sounds sounded wrong incorrect right true correct mistake mistaken misspoke sorry
rephrase harsh rude mean unfair stupid silly dumb weird awkward bad sense nonsense screwed messed write wrote written
minute moment second sec try start over differently better
""".split())


# "I'll be there in a minute." holds only such words too, and is none.
REMARK_START = re.compile(rf"(?i)(?:(?:{LEAD_WORDS}|so|and|but|yes|totally|completely|all|just)\b[\s,]*)*"
                          r"(?:that|this|let me|wait|hold|hang|wrong|not|what i|i (?:messed|screwed|misspoke))\b")
# These may also be about something else: "I said hello to Tom."
MAY_SPEAK_OF_THE_WORDS = re.compile(rf"(?i)(?:(?:{LEAD_WORDS}|hmm|so|and|but)\b[\s,]*)*"
                                    r"(?:that|this|it|i|let me|my|what was i)\b(?=.*\b(?:mean|meant|say|saying|said|sound|"
                                    r"sounds|wrong|incorrect|right|true|correct|mistake|mistaken|misspoke|sorry|rephrase)\b)")


# "Don't write that.", "I don't want that in the notes." and "Not in this email." are about the text, never part of it.
NOT_TO_WRITE = re.compile(r"(?i)(?:\w+ ){0,2}(?:don't|do not|didn't|shouldn't)(?: \w+){0,2} "
                          r"(?:(?:write|type|include|mention|put|say) (?:that|this|it)\b|(?:want|need) (?:that|this|it) (?:in writing|in there|"
                          r"in (?:the|this|my) (?:text|e-?mail|message|notes?|report|letter|minutes|document|summary|ticket))\b)"
                          r"|not in (?:the|this|my) (?:text|e-?mail|message|notes?|report|letter|minutes|document|summary|ticket)$")


def is_aside(sentence):
    """Is this about the words just said ("That's not what I meant") and not part of the text?"""
    sentence = sentence.strip(" .,!?…")
    words = set(re.findall(r"[^\W_]+", sentence.lower()))
    return bool(ASIDE.fullmatch(sentence) or REMARK_START.match(sentence) and words & REMARKS_ON_WORDS
                and words <= REMARK_WORDS | REMARKS_ON_WORDS)


def may_be_aside(sentence):
    """Can this, right beside a command, be about the words said before it? "That's the wrong day." can."""
    return is_aside(sentence) or bool(MAY_SPEAK_OF_THE_WORDS.match(sentence.strip(" .,!?…")))


def _is_remark_or_unclear(sentence):
    """may_be_aside, or anything short that only points back: "That's an old figure.", "Wrong street."
    When this is wrong, a model is asked without need."""
    words = set(re.findall(r"[^\W_]+", sentence.lower()))
    return (may_be_aside(sentence) or bool(words & REMARKS_ON_WORDS) and words <= REMARK_WORDS | REMARKS_ON_WORDS
            or len(words) <= 9 and bool(re.match(r"(?i)\W*(?:that|this|wrong|not)\b", sentence)))


def _topics(sentence):
    """The words that show what a sentence is about."""
    return {word for word in re.findall(r"[^\W\d_]{3,}", sentence.lower())
            } - REMARK_WORDS - REMARKS_ON_WORDS - DETERMINERS - AUXILIARIES - MORE_PREPOSITIONS - SUBJECTS


def says_again(earlier, later):
    """Does `later` start like `earlier`: "The wedding is in Lisbon." and "The wedding is in Porto."?"""
    one, two = ([word.lower() for word in re.findall(r"[\w']+", text)] for text in (earlier, later))
    same = 0
    while same < min(len(one), len(two)) and one[same] == two[same]:
        same += 1
    return same > 2 or same == 2 and bool(_topics(earlier) & _topics(later))


def said_before_it(earlier, later):
    """What comes in `earlier` before the words with which `later` starts: "Tell Mark" for "Tell Mark the server
    is down" and "the server is slow". Empty if `later` starts otherwise, or like the whole of `earlier`."""
    one, two = (list(re.finditer(r"[\w']+", text)) for text in (earlier, later[:LOOK_BACK]))
    start = [word.group().lower() for word in two[:2]]
    if len(start) < 2 or [word.group().lower() for word in one[:2]] == start:
        return ""
    for place in range(len(one) - 2, 0, -1):
        if [word.group().lower() for word in one[place:place + 2]] == start:
            return earlier[:one[place].start()]
    return ""


def _may_be_a_remark(sentence, before, after):
    """Can the sentence before a command be about the one before it: "Too formal.", "Oh shoot", "I misread that."?
    What follows a command often says the same thing again, and so shows which sentence was meant."""
    words = [word.lower() for word in re.findall(r"[\w']+", sentence)]
    if len(words) < 6 and set(words) & (REMARKS_ON_WORDS | {"off", "outdated", "old", "apologies"}):
        return True  # "The date is wrong."
    if re.match(r"(?i)(?:the|that|this|my) (?:number|amount|figure|price|date|time|name|address|total|notes?)s? (?:is|are|was|were) ", sentence):
        return True  # "The number is from last year."
    again = _topics(re.split(r"[.!?](?:\s|$)", after.strip())[0])
    if again & _topics(sentence):
        return False
    if again & _topics(before[_last_sentence(before) or 0:]) or says_again(before[_last_sentence(before) or 0:], after):
        return True
    # "I don't want that in writing."
    return bool({"it", "that", "this"} & set(words)) and bool({"i", "you", "we"} & set(words)) or len(words) < 6 and (words[0] not in IMPERATIVES | ARTICLES | POSSESSIVES | {"he", "she", "they"}
                               or bool({"it", "that", "this"} & set(words)))


REQUEST_BEFORE = {"please", "you", "to", "don't", "didn't", "never", "will", "should", "must",
                  "can", "could", "would", "and", "just", "not"}
REQUEST = re.compile(r"(?i)\b(?:please|(?:can|could|would|will) (?:you|we|someone)|to|don't|didn't|never|i'll|we'll|"
                     r"should|must|(?:i|we|you) (?:can|could|will|would))(?: (?:please|just|also))? $")
# A sentence with one of these may hold more than the speaker took back.
SEVERAL_CLAUSES = re.compile(r"(?i)[,;:]|\.\.|…|\s[-–—]\s|\b(?:and|but|then|or|because|so|plus|also)\b|"
                             r"\b(?:new line|new paragraph|next paragraph)\b|"
                             r"^(?:if|when|once|unless|while|after|before)\b")

IMPERATIVES = {"archive", "email", "call", "send", "tell", "ask", "ship", "add", "use", "fix", "check", "put",
               "move", "set", "open", "write", "create", "update", "go", "start", "stop", "keep", "get", "give",
               "take", "try", "do", "don't", "please", "run", "look", "remind", "schedule", "book", "buy",
               "review", "change", "show", "leave", "bring", "turn", "delete", "remove", "make", "find",
               "forward", "reply", "message", "text", "cancel", "meet", "read", "test", "deploy", "merge",
               "refactor", "rename", "rewrite", "replace", "implement", "build", "install", "commit", "push",
               "pull", "debug", "explain", "summarize", "draft", "finish", "invite", "pay", "order", "pick"}
QUESTION_STARTS = {"can", "could", "do", "does", "did", "is", "are", "will", "would", "should", "have", "has",
                   "what", "when", "where", "who", "why", "how"}
DETERMINERS = {"the", "this", "that", "these", "those", "there", "my", "our", "your", "his", "her", "their", "its"}
VERBS = {"is", "are", "was", "were", "has", "have", "had", "will", "would", "can", "could", "should", "must",
         "might", "may", "do", "does", "did", "isn't", "aren't", "wasn't", "won't", "can't", "doesn't", "don't",
         "didn't", "need", "needs", "needed", "want", "wants", "go", "goes", "went", "get", "gets", "got", "make",
         "makes", "made", "take", "takes", "took", "look", "looks", "looked", "work", "works", "worked",
         "start", "starts", "started", "ship", "ships", "shipped", "seem", "seems", "fail", "fails", "failed"}
NOUN_LIKE_VERBS = {"may", "work", "works", "start", "starts", "look", "looks", "need", "needs", "ship", "ships", "take", "takes",
              "make", "go", "get", "want"}
# Words a new clause opens with. Any other may be a name, a noun or a verb.
CLAUSE_STARTS = IMPERATIVES | QUESTION_STARTS | DETERMINERS | {
    "and", "but", "so", "because", "then", "also", "please", "let", "let's", "maybe", "however", "thanks", "thank", "yes",
    "no", "which", "everyone", "everybody", "someone", "nobody", "everything", "nothing", "otherwise"}
WH_WORDS = {"what", "when", "where", "who", "why", "how"}
# These open a new remark and never go on with the old one.
REMARKS = {"but", "so", "then", "also", "please", "let", "let's", "maybe", "however", "thanks", "thank", "otherwise",
           "everyone", "everybody", "someone", "nobody", "everything", "nothing", "sorry", "okay", "ok", "yeah", "cheers",
           "anyway", "hopefully"}
# None of these can be the verb that "can't" or "didn't" still waits for.
NO_BARE_VERB = (CLAUSE_STARTS - IMPERATIVES - {"have", "also", "let"}) | MORE_PREPOSITIONS - {"back"} | {
    "a", "an", "another", "next", "last"}
STARTS_A_PART = {"and", "but", "or", "so", "that", "which", "who", "if", "when", "because", "before", "after", "until"}
FINITE = {"is", "are", "was", "were", "has", "can", "could", "will", "would", "should"}
MODALS = {"can", "could", "will", "would", "should", "may", "might", "must"}
PEOPLE = {"everyone", "everybody", "someone", "nobody", "everything", "nothing"}
NUMBER_ALONE_AFTER = {"at", "by", "after", "before", "until", "till", "since", "in", "on", "is", "was", "turns", "turned",
                      "room", "page", "slide", "step", "line", "number", "ticket", "bug", "item", "question", "table",
                      "gate", "floor", "building"}
_GOES_ON = "|".join(sorted(MORE_PREPOSITIONS - {"before", "after", "until"}))
# "5, um, people coming": after the noun the sentence ends or adds to it.
NOUN_ENDS = re.compile(rf"(?i)[ ,]*[\w']+(?:\s*(?:[.!?,;]|$)|\s+(?:{_GOES_ON}|and|or|who|that|which|\w+ing|today|"
                       r"tomorrow|tonight|yesterday|now|already|left|each|total|per|if|when|because|then|please)\b)")
# "Make it, um, bigger.", "keep it, um, simple for now."
WORD_ENDS_IT = re.compile(rf"[ ,]*(?:(?i:{DAYS})|[a-z0-9:]+)(?:\s*(?:[.!?,;]|$)|\s+(?:{_GOES_ON}|and|or|then|than|enough|"
                          r"please|when|if|so|because)\b)")
# "Make it Tuesday", "let's say 4": these change one detail of what was said.
ONE_DETAIL = re.compile(r"(?i)^(?:(?:make|change|move|call|put|set) (?:it|that)|let's (?:say|do|make|go with|try)|"
                        r"(?:what|how) about|say|try|use)\b|\b(?:instead|rather|too|as well)\b")


PAST = {"died", "broke", "left", "hit", "quit", "ran", "came", "went", "said", "told", "asked", "made", "took", "saw",
        "lost", "sent", "spent", "built", "sat", "ate", "gave", "knew", "felt", "met", "paid", "kept", "began", "wrote",
        "heard", "stood", "held", "drove", "flew", "slept", "spoke", "bought", "brought", "caught", "taught", "won",
        "threw", "chose", "fell", "grew", "became", "forgot", "stole", "cut", "put", "shut", "just"}
# As nouns these stand in a description: "a lot of work".
ALSO_NOUNS = {"need", "want", "go", "get", "make", "take", "look", "work", "start", "ship"}


def has_verb(words):
    """Does a clause such as "my phone died" or "the shop was closed" say something
    happened? A relative clause ("the one that broke", "the best I did") does not count."""
    for i, w in enumerate(words):
        if i and (w in ("that", "who", "which", "where", "when") or w.split("'")[0] in SUBJECTS):
            return False
        if (w in VERBS - ALSO_NOUNS or w in PAST or re.search(r"[a-z]'(?:s|re|ll|ve|d)$", w) and w[-2:] != "'s"
                or len(w) > 4 and re.search(r"[^e]ed$", w) and w not in NUMBER_WORDS):
            return True
    return False


def _starts_with_a_name(after):
    return bool(re.match(r"[ ,]*(?!I\b)[A-Z]", after))


def opens_clause(word):
    return word in CLAUSE_STARTS or word.split("'")[0] in SUBJECTS | DETERMINERS


def full_clause(after):
    """Can this stand alone in place of the deleted sentence? A few words such as
    "Tuesday" or "the blue one" replace only a part of it."""
    sentence = re.split(r"[.!?]+(?:\s|$)|\n", after[:LOOK_BACK].strip())[0]
    sentence = re.sub(r"(?i)^(?:(?:so|okay|ok|now|well|and|but),?\s+)+", "", sentence)
    words = [w.lower() for w in re.findall(r"[\w']+", sentence)]
    if len(words) < 2 or ONE_DETAIL.search(sentence):
        return False
    first = words[0]
    if first in IMPERATIVES:
        # Not "email address": an object has to follow.
        return (len(words) > 3 or words[1] in DETERMINERS | {"a", "an", "me", "him", "them", "us", "it", "to", "in"}
                or bool(re.match(r"\S+ [A-Z]", sentence)))
    if first == "let's" or first in QUESTION_STARTS:
        return len(words) > 2
    if first.split("'")[0] in SUBJECTS:
        # "It's on Tuesday" still talks about the deleted sentence.
        return len(words) > 4 or (first in ("i", "we", "you") and len(words) > 2 and words[1] != "and")
    if first in DETERMINERS | {"a", "an"}:
        for w, before, following in zip(words[1:], words, words[2:] + [""]):
            if w in VERBS - NOUN_LIKE_VERBS or re.search(r"[a-z]'(?:s|re|ll)$", w):
                return True
            # "The tests need work." and "The plan may change.", but not "my work phone" or "the twelfth of May"
            if w in NOUN_LIKE_VERBS and following and (
                    before != "of" and following.isalpha() and following not in MORE_PREPOSITIONS | {"at", "in", "on", "and", "or"}
                    if w == "may" else before.endswith("s") != w.endswith("s")):
                return True
            if w in SUBJECTS | {"that", "which", "who", "where"}:
                return False  # "the one that is blue"
    return False


def _last_sentence(text):
    """Where the last sentence of `text` starts, or None when that is unclear."""
    end = len(text.rstrip(" .!?"))
    for m in reversed(list(re.finditer(r"[.!?] |\n", text[:end]))):
        if m.group(0) == ". ":
            kind = _full_stop(text, m.start())
            if kind == "no":
                continue
            if kind == "maybe" or text[m.end():m.end() + 1].islower():
                return None
        return m.end()
    return 0


def _is_request(verb, before, after):
    """"Can you delete that?", "cut that down", "forget that I asked": the words
    of a command inside an ordinary sentence."""
    if verb == "forget":
        return bool(re.match(r" \w", after))
    if verb in ("scratch", "strike"):
        return False  # hardly ever said to a person
    return bool(REQUEST.search(before[-40:]) or verb == "cut" and re.match(r"(?i) (?:down|off|out|short|in half)\b", after))


def _apply_cuts(text):
    """Delete the sentence said just before "cut that".

    Returns (text, ok). ok is False, and the text unchanged, when a command is
    ambiguous: "delete that file", or a replacement for one detail only.
    """
    original, from_ = text, 0
    while True:
        m = CUT_COMMAND.search(text, from_)
        if not m:
            return text, True
        lead, after = text[: m.start()], text[m.end():]
        verb = m.group(1).lower()
        if _is_request(verb, lead, after):
            from_ = m.end()
            continue
        if _prev_word(lead) in REQUEST_BEFORE:
            return original, False
        answer = ""
        while True:
            word = LEAD_BEFORE_COMMAND.search(lead[-20:])
            if not word:
                break
            answer = word.group(0).strip(" ,").lower()
            lead = lead[: len(lead) - len(word.group(0))]
        lead = lead.rstrip(" ")
        # "delete that" / "remove that" are usually real requests ("Can you
        # delete that?"), and so is any command inside a sentence or a question.
        # "Cut that. ..." with nothing before it has nothing to delete.
        if verb in ("delete", "remove") or not lead or lead[-1] not in ".,!?;:\n":
            return original, False
        # "Is it done? No, scratch that.": the "no" may be the answer.
        if answer == "no" and lead[-1] == "?":
            return original, False
        # "cut that the onboarding...": Hex dropped the punctuation, but a new
        # clause starts right after "that", so it is still the command.
        ended = re.match(r"(,? please)?\s*(?:[.,!]|$)", after, re.I)
        if ended:
            after = after[ended.end():].lstrip(" ")
            # "Cut that, please.", "Cut that, and add the chart.": said to the reader.
            if (ended.group(1) and verb in ("cut", "forget")
                    or re.match(r"(?i)(?:and|then|so|but|also|plus)\b", after)):
                return original, False
        elif not re.match(r"(?i) (?:the|i|we|it|it's|let's|you|they|my|our) ", after):
            return original, False  # "cut that wire"
        if after.strip(" .!") and not full_clause(after):
            return original, False  # also a second "scratch that"
        # "Scratch that. That was a mistake.": it may be about the command or about the sentence before.
        following = re.split(r"[.!?](?:\s|$)", after.strip())[0]
        if _is_remark_or_unclear(following) or NOT_TO_WRITE.match(following):
            return original, False
        before = lead.rstrip(" ,;:")
        start = _last_sentence(before)
        if start is None:
            return original, False
        deleted = before[start:].strip(" .!?")
        begin = said_before_it(deleted, after).strip(" ,")
        if begin and not ONLY_LEAD_WORDS.fullmatch(begin):
            return original, False  # "Tell Mark the server is down, scratch that, the server is slow."
        if (SEVERAL_CLAUSES.search(deleted) or len(deleted.split()) < 2 or before[:start].strip()
                and _may_be_a_remark(deleted, before[:start], after)
                or ONLY_LEAD_WORDS.fullmatch(deleted) or _is_remark_or_unclear(deleted)):
            return original, False
        kept = before[:start]
        text = _settle(kept + START + after)
        from_ = max(0, len(kept) - 1)


# --- "New line" ------------------------------------------------------------

# "Split on tab, new line, or space": here a new line is one of the characters.
CHARACTER = r"(?:tab|space|comma|semicolon|colon|dash|hyphen|slash|backslash|quote|period|dot|pipe)s?"
CHARACTER_BEFORE = re.compile(rf"(?i)\b{CHARACTER}$")
# These are characters only next to one of the others.
LIST_CHARACTER = CHARACTER[:-3] + r"|whitespace|return|carriage return|letter|digit|number|underscore|bracket)s?"
IN_A_LIST = re.compile(rf"(?i),? (?:or|and) (?:(?:an?|the|any) )?[\"']?{CHARACTER}\b|"
                       rf", {LIST_CHARACTER}, (?:(?:or|and) )?{LIST_CHARACTER}\b")
# But "phone number, new line, number of guests" is a list of its own.
MORE_IN_A_LIST = re.compile(rf"(?i),? (?:(?:or|and) )?(?:(?:an?|the|any) )?{LIST_CHARACTER}\b"
                             rf"(?! (?:of|from|for|to|{'|'.join(NUMBERS)}|\d+)\b)")
LIST_GOES_ON = re.compile(rf"(?i)\.?\s*$|, (?:etc|as well as|but not|or|and|(?:an? )?{CHARACTER})\b(?! (?:then|please)\b)(?: ([\w']+))?")


def _is_a_character(before, comma, after):
    """"Split on tab, new line, or space", but "I left a quote, new line, and I hope you like it"."""
    if IN_A_LIST.match(after) or MORE_IN_A_LIST.match(after) and re.search(rf"(?i)\b{LIST_CHARACTER}$", before):
        return True
    goes_on = comma and CHARACTER_BEFORE.search(before) and LIST_GOES_ON.match(after)
    word = (goes_on.group(1) or "").lower() if goes_on else ""
    return bool(goes_on) and word not in IMPERATIVES and word.split("'")[0] not in SUBJECTS


def _apply_layout(text):
    """"new line" / "new paragraph" when said as a standalone command, which is
    only certain when punctuation or a line break comes before it."""
    def fix(m):
        if "line" in m.group(2) and _is_a_character(
                text[max(0, m.start() - LOOK_BACK):m.start()], m.group(1) == ",", text[m.end():]):
            return m.group(0)
        return m.group(1) + ("\n\n" if "paragraph" in m.group(2).lower() else "\n") + EDIT
    text = re.sub(
        r"(^|[.,!?:;\n]) ?([Nn]ew line|[Nn]ew paragraph|[Nn]ext paragraph)(?= ?[.,](?: |\n|$)|$| [A-Z]|\n)", fix, text)
    return text, not re.search(r"(?i)\b(?:new line|new paragraph|next paragraph)\b", text)


# --- Spoken punctuation ----------------------------------------------------

# "the trial period ends": after these words "period" is the noun, not the mark.
PERIOD_NOUN_BEFORE = ARTICLES | POSSESSIVES | {
    "trial", "grace", "waiting", "notice", "billing", "cooling", "holding", "vesting", "review"}
# These describe a mark, so the word that follows is not a command.
MARK_ADJECTIVES = {
    "missing", "extra", "trailing", "leading", "another", "more", "oxford", "serial", "single", "double",
    "last", "next", "final", "complete", "big", "huge", "real", "giant", "major", "stray", "wrong", "optional", "first",
    "second", "third", "inverted", "misplaced", "unnecessary", "literal", "actual", "little", "small", "whole",
    "any", "no", "some", "which", "these", "those", "both", "either", "open", "main", "only", "remaining", "round"}
# "add comma", "split on comma", "command comma". The list can never be
# complete: _is_mark also looks at the shape of the sentence.
MARK_VERBS = {
    "add", "adds", "added", "use", "uses", "used", "using", "insert", "press", "hit", "type", "types", "typed", "put",
    "place", "remove", "removed", "delete", "replace", "need", "needs", "want", "wants", "find", "see", "called", "say",
    "says", "said", "write", "command", "control", "cmd", "ctrl", "shift", "option", "alt", "tab", "enter", "escape", "word", "character", "symbol",
    "key", "of", "with", "by", "on", "to", "for", "from", "after", "before", "between", "without", "or", "and",
    "as", "is", "are", "was", "has", "like", "than", "via", "into", "per", "include", "includes", "contains",
    "be", "been", "have", "had", "forgot", "forget", "forgets", "require", "requires", "expect", "expects", "allow",
    "allows", "missed", "shows", "deserves", "in", "at", "about", "over", "under", "if", "when", "where", "why", "how",
    "because", "that", "not", "means", "ends", "lack", "lacks", "lacked", "overuse", "overuses", "strip", "strips",
    "skip", "skips", "drop", "drops", "avoid", "prefer", "ignore", "ignores"}
MARK_NOUN_AFTER = re.compile(
    r"(?i)[ -]?(?:separated|delimited|splices?|keys?|characters?|symbols?|signs?|operators?|buttons?|"
    r"(?:is|are|was|can|could|will|would|should|has|does|may|might|must)\b(?! (?:i|you|we|they|he|she|it|that|this|there)\b)|"
    r"instead|belongs|goes|(?:and|or) (?:an? )?(?:comma|semicolon|colon|period|full stop|"
    r"space|tab|dash))\b")
MARKS = {"question mark": "?", "exclamation mark": "!", "exclamation point": "!",
         "full stop": ".", "semicolon": ";", "comma": ","}
DETERMINED_MARK = re.compile(
    r"(?i)\b(?:a|an|the|this|that|my|your|his|her|its|our|their|one|two|three|"
    r"add|insert|remove|delete|replace|use|press|type|missing)(?: [\w'-]+){1,2} ?,?\s*$")
COLOURED_MARK = re.compile(
    r"(?i)\b(?:a|an|the|one)(?: [\w'-]+)? (?:red|yellow|orange|green|blue|black|white|gr[ae]y|bold|large|tiny|"
    r"flashing|blinking|upside[ -]down)\s*$")


# One of these alone can stand before a mark. Any other lone word may be a verb: "skip comma".
OPENERS = {"hi", "hello", "hey", "thanks", "yes", "no", "yeah", "okay", "ok", "so", "well", "however", "anyway", "also",
           "finally", "first", "second", "then", "now", "today", "yesterday", "tomorrow", "sorry", "cheers", "regards",
           "congratulations", "great", "wow", "please", "actually", "otherwise", "sincerely"}
GREETING = re.compile(r"(?i)(?:hi|hello|hey|dear|thanks|thank you|good (?:morning|afternoon|evening|night)|best|kind|"
                      r"warm|many)\b(?: [\w']+){0,3}")
# The word after one of these is a verb, so a mark after that is its object:
# "you forgot comma", "does not allow comma".
BEFORE_A_VERB = {"i", "we", "they", "he", "she", "to", "not", "never", "can", "could", "should", "would", "must",
                 "may", "might", "will", "do", "does", "did", "cannot"}
# These need no object: "let me know full stop", "if you agree comma".
NO_OBJECT = OPENERS | AUXILIARIES | {
    "it", "that", "this", "you", "me", "us", "them", "him", "her", "know", "think", "agree", "go", "come", "see", "wait",
    "help", "leave", "say", "work", "works", "worked", "arrive", "talk", "too",
    "broke", "won", "lost", "failed", "crashed", "stopped", "started", "finished", "ended", "happened", "changed"}
AFTER_A_STOP = {"see", "talk", "looking", "hope", "hopefully", "best", "regards", "kind", "cheers", "love", "good", "great",
                "sorry", "today", "tomorrow", "yesterday", "now"}
# These open a clause, but they also follow a noun: "strips comma and adds a space".
JOINS = {"and", "or", "but", "because", "so", "which", "that", "then", "after", "before", "when", "if", "until", "while"}
# "Is he a doubtful question mark?", "came to a grinding full stop".
AN_ODD_MARK = re.compile(r"(?i)(?<!\bwhat )\ban?(?: [\w'-]+){1,2} $")
TO_A_STOP = re.compile(r"(?i)\bto an?(?: [\w'-]+)? $")
MARK = re.compile(r"(?i)\b(question mark|exclamation (?:mark|point)|full stop|semicolon|comma)\b")
QUESTION_IN_CLAUSE = re.compile(r"(?i)(?:^|[,;] ?|\b(?:comma|and|but|so|or|okay|ok|well|then|hey|hi|sorry|please) )(?:"
                                + "|".join(QUESTION_STARTS) + r"|which|whose|any|isn't|aren't|don't|doesn't|didn't|won't|"
                                r"can't|couldn't|shouldn't)\b")


def _names_the_mark(clause):
    """Does the clause end on a verb, so that the mark is its object?"""
    words = [w.lower() for w in re.findall(r"[\w']+", clause)]
    if len(words) < 2:
        return bool(words) and words[0] not in OPENERS
    verb = (words[-2] in BEFORE_A_VERB or words[-2].endswith("n't")
            or SUBJECT_FIRST.search(clause[:-len(words[-1])].rstrip()))
    return bool(verb) and words[-1] not in NO_OBJECT


def _ends_a_clause(clause):
    """"Thanks for the update", but "Now tap" and "Our parser handles" may wait for "comma" as their object."""
    words = ["", ""] + [w.lower() for w in re.findall(r"[\w']+", clause)]
    return words[-1] in NO_OBJECT | {"home", "there", "here", "again", "soon", "later", "already", "done", "day", "night",
                                       "week", "morning", "today", "tonight", "yesterday", "tomorrow"} or words[-2] in ARTICLES | POSSESSIVES or bool(
        re.search(r"[a-z,] [A-Z][a-z]+$", clause) or re.fullmatch(r"(?:is|are|was|were)(?:n't)?|been|\w+'(?:m|s|re)", words[-2]))


def _is_mark(symbol, before, after, dictated=False):
    """Is this "comma" a command, and not a word in the sentence? Only a clear one
    is. Any other stays, and _has_spoken_mark then flags it."""
    prev, clause = _prev_token(before), _clause(before).strip(" ,")
    ends = symbol in ".?!"
    if not prev or prev in ARTICLES | POSSESSIVES | MARK_ADJECTIVES | MARK_VERBS or (
            _is_number(prev) and not ends):
        return False
    if re.match(r"[-'/\w]", after) or MARK_NOUN_AFTER.match(after):
        return False
    if symbol in ".!" and not clause:  # "Good job everyone. Exclamation mark."
        return True
    following = _next_word(after)
    typed = bool(re.match(r" ?[.,?!;:]", after))
    joined = re.match(r"\W*\w+ ([\w']+)", after) if following in JOINS else None
    starts = (opens_clause(following) and following not in JOINS
              or bool(joined) and joined.group(1).lower().split("'")[0] in SUBJECTS | {"then"} and _ends_a_clause(clause)
              or bool(re.match(r"[ .,]*[\"\u201cA-Z0-9]", after)))
    if symbol in "?!":
        asks = bool(QUESTION_IN_CLAUSE.search(clause))
        if COLOURED_MARK.search(before) or following and not starts:
            return False
        if AN_ODD_MARK.search(before) and not (asks and dictated):
            return False
        if symbol == "?":  # "The launch is still one open question mark" does not ask.
            return not clause or asks and prev != "there" or dictated and not following
        return dictated or not typed and not _names_the_mark(clause)
    if dictated:
        return symbol != "." or not TO_A_STOP.search(before)
    if typed or _names_the_mark(clause):
        return False
    if symbol == ".":
        return not TO_A_STOP.search(before) and (not following or starts or following in AFTER_A_STOP)
    if not clause or DETERMINED_MARK.search(before):
        return False
    return starts or bool(GREETING.fullmatch(clause))


def _speaks_its_marks(text):
    """Is every mark in this text a spoken one? "We need eggs comma milk comma and
    bread full stop": then none of them is a word in a sentence."""
    text = text.strip()
    typed = text[-1:] in ".?!"  # Hex may add one at the end
    text = text.rstrip(" .?!")
    marks = list(MARK.finditer(text))
    if not marks or marks[-1].end() != len(text) or MARKS[marks[-1].group(1).lower()] not in ".?!":
        return False
    if re.search(r"[.,?!;:](?=\s|$)", text):
        return False
    return not typed or len(marks) > 2 or any(
        _is_mark(MARKS[m.group(1).lower()], text[max(0, m.start() - LOOK_BACK):m.start()], text[m.end():m.end() + 60])
        for m in marks[:-1])


def _spoken_punctuation(text):
    """"send it by Friday question mark" -> "send it by Friday?"."""
    dictated = _speaks_its_marks(text)
    out, pos = [], 0
    for m in MARK.finditer(text):
        symbol = MARKS[m.group(1).lower()]
        before = text[max(0, m.start() - LOOK_BACK):m.start()]
        # Not in "e-comma" or a quoted "comma".
        if before[-1:] not in ("", " ", "\n") or not _is_mark(
                symbol, before, text[m.end():m.end() + 60], dictated):
            continue
        # Hex often adds its own punctuation around the spoken words.
        said = text[pos:m.start()].rstrip(" ,.;:" + symbol) if symbol != "." else text[pos:m.start()].rstrip(" ,")
        pos = m.end()
        swallowed = re.match(r" ?[.,?!]?", text[pos:pos + 2]).group(0)
        pos += len(swallowed)
        spaced = " " if swallowed.startswith(" ") or text[pos:pos + 1] == " " else ""
        out += [said, symbol + spaced + (START if symbol in ".?!" else EDIT)]
    out.append(text[pos:])
    return "".join(out)


# --- Times -----------------------------------------------------------------

ZONES = "e[sd]?t|p[sd]?t|c[sd]t|m[sd]t|gmt|utc|bst|cet|cest|ist|aest|eastern|pacific|central"
# "One PM" and "two PM roles" can be project managers, and "I for one am happy"
# is a verb. Without dots it is a time only where a time fits.
PM_IS_A_PERSON_BEFORE = {"have", "has", "had", "need", "needs", "hire", "hired", "want", "with", "only", "another"}
TIME_BEFORE = {"at", "around", "until", "till", "before", "after"}
HOUR_BEFORE = TIME_BEFORE | ARTICLES | POSSESSIVES | {"by", "from", "about", "to", "say", "it", "it's", "is", "does",
                                                      "will", "would", "between", "monday", "tuesday", "wednesday",
                                                      "thursday", "friday", "saturday", "sunday"}
TIME_AFTER = re.compile(
    rf"(?i)\s*(?:$|[.,;:!?)\n-])|\s+(?:(?:on |this |next )?{DAYS}|{ZONES}|{MONTHS}|today|tonight|tomorrow|sharp|or|"
    r"works?|is|was|would|sounds|instead|please|okay|ok|if|because|but|so|to|until|till|and|then|with|for|at|in|from)\b")
HOUR_AFTER = re.compile(rf"(?i)\s+(?:to|until|till|and|or) (?:\d|(?:{'|'.join(NUMBERS)}) [ap]\.?m)")
PLURAL_AFTER = re.compile(r"(?i)\s+(?!(?:works|is|was|sounds|suits|this|does|has|as|thanks|unless|always)\b)"
                          r"(?:[a-z]+[^s\W]s|people|staff)\b")


def _is_clock_time(hour, letters, prev, after):
    """Without dots: "at three PM" is a time, "three PM tools" and "for one am" are not."""
    if PLURAL_AFTER.match(after):
        return False
    if letters in ("am", "PM") and hour == "one":  # "I for one am with you", "one PM and two designers"
        return prev in TIME_BEFORE or bool(HOUR_AFTER.match(after))
    return prev in HOUR_BEFORE or bool(TIME_AFTER.match(after))


# "On Monday at", "Every day at": the sentence has only given its time so far.
ONLY_A_TIME = re.compile(
    rf"(?i)\s*(?:(?:so|then|and|also|on|at|by|from|to|around|about|until|till|after|before|between|every|each|next|this|"
    rf"the|today|tomorrow|yesterday|tonight|morning|afternoon|evening|night|day|weekday|week|{DAYS}s?|{MONTHS}|"
    rf"\d+(?:st|nd|rd|th)?|{'|'.join(NUMBER_WORDS)}|[ap]\.?m\.?)[\s,]+)+")
PLACE_TIME = re.compile(r"\s+(?:[A-Z][\w']*\s+){1,3}time\b(?! (?:is|was|will)\b)")


def _time_ends_sentence(clause, after):
    """A capital follows "3 p.m.": is the last dot a full stop too? "yes", "no" or "maybe"."""
    word = re.match(r"\s+([\w']+)", after).group(1)
    # "The call is on Friday and is at 3 p.m. Okay, talk soon." reads right with "p.m."
    if word.lower() in ("ok", "okay") and not re.match(r"\s+\w+\?", after) and re.search(
            r"(?i)[^,] (?:and|so|but|then) (?:is|are|would|will|does)\b", clause):
        return "maybe"
    # "Is 3 p.m. OK?", but "Can do 3 p.m. Okay, see you then."
    if re.match(r"(?i)\s+(?:ok|okay)\b(?:\W*$|\s*\?| (?:with|for|or|to)\b)", after) and re.search(
            r"(?i)(?:^|, |\b(?:and|so|but|then) )\W*(?:is|are|would|will|does|how about)\b", clause):
        return "no"
    # "Is 3 p.m. OK if I bring Sam?"
    asked = re.search(r"(?i)(?:^|, |\b(?:and|so|but|then) )\W*(?:is|are|would|will|does|how about)\b(.*)$", clause)
    if word.lower() in ("ok", "okay") and asked and (not asked.group(1).strip() or ONLY_A_TIME.fullmatch(asked.group(1) + " ")):
        return "no"
    # "Is dinner at 7 p.m. OK if I bring Sam?" may also be "Is Tom here at 7 p.m. Okay, thanks."
    if word.lower() in ("ok", "okay") and (asked or re.match(r"(?i)\W*(?:can|could|shall|should) (?!do\b)", clause)):
        return "maybe"
    name = word.split("'")[0] == "I" or not (opens_clause(word.lower()) or word.lower() in OPENERS)
    if PLACE_TIME.match(after) or re.match(rf"(?i)\s+(?:{ZONES}|{MONTHS})\b", after):
        return "no"
    if re.match(rf"(?i)\s+{DAYS}\b(?!\s+(?:is|was|will|works|we|i)\b)", after):
        return "no"
    if ONLY_A_TIME.fullmatch(clause):  # "On Monday at 3 p.m. I have a call."
        return "no" if name else "maybe"
    words = [w.lower() for w in re.findall(r"[\w']+", clause)]
    # "If you land before 6 p.m. I can pick you up."
    if not words or words[0] in ("if", "when", "whenever", "once", "unless", "until", "while", "after", "before", "since"):
        return "maybe"
    if word.split("'")[0] == "I":
        said = words[0] in IMPERATIVES | {"let's"} or any(w in VERBS or w.split("'")[0] in SUBJECTS for w in words)
        return "yes" if said else "maybe"
    return "maybe" if name else "yes"


def _times(text):
    """"three pm", "3 p. M.", "3 P.M." -> "3 pm"."""
    def fix(m):
        said, hour, letter = m.group(0), m.group(1), m.group(2)
        before, after = m.string[max(0, m.start() - LOOK_BACK):m.start()], m.string[m.end():m.end() + 60]
        dotted, prev = bool(m.group(3)), _prev_token(before)
        spelled = hour.lower() in NUMBERS
        if not spelled and int(re.match(r"\d+", hour).group(0)) > 23:
            return said
        # "four ten pm" and "three to four pm": converting only the last number
        # would leave half the time in words.
        if spelled and (_is_number(prev) and not before.rstrip().endswith(",") or
                        re.search(r"(?i)\b(?:" + "|".join(NUMBERS) + r") (?:to|or|and|till|until|through) $", before)):
            return said
        if not dotted:
            if letter.lower() == "a" and re.match(r"\s+I\b", after):
                return said  # "which one am I"
            if prev in PM_IS_A_PERSON_BEFORE:
                return said
            # Digits before "AM" or "pm" are always a time, digits before "PM" can count people.
            if (spelled or letter == "P") and not _is_clock_time(hour.lower(), said[-2:], prev, after):
                return said
        hour = str(NUMBERS[hour.lower()]) if spelled else hour
        time = f"{hour} {letter.lower()}m"
        if not m.group(4) or not re.match(r"\s+[A-Z]|\s*$", after):
            return time
        ends = _time_ends_sentence(_clause(before), after) if dotted and after.strip() else "yes"
        if ends == "maybe" or prev in ARTICLES | POSSESSIVES and after.strip():
            return f"{hour} {letter.lower()}.m."  # "the 3 p.m. Zoom call" reads right either way
        return time + ("." if ends == "yes" else "")
    hours = "|".join(NUMBERS) + r"|\d{1,2}(?:[:.]\d{2})?"
    return re.sub(rf"(?i)(?<![\w$.:,'])({hours})\s?([ap])(?:(\.)\s?)?m\b(\.(?!\.)|\.(?=\.{{3}}(?!\.)))?(?![\w&'/]|-[a-z])",
                  fix, text)


# --- Self-corrections ------------------------------------------------------

VALUE_KINDS = [
    ("time", r"\d{1,2}(?::\d{2})? ?[ap]m"),
    ("clock", r"\d{1,2}:\d{2}"),
    ("money", r"\$\d[\d,]*(?:\.\d+)?"),
    ("percent", r"\d+(?:\.\d+)? ?(?:%|percent)"),
    ("weekday", DAYS),
    ("relative-day", r"today|tonight|tomorrow"),
    ("month", MONTHS),
    ("number", r"\d+(?:\.\d+)?|" + "|".join(list(NUMBERS) + ["twenty", "thirty", "forty", "fifty", "hundred"])),
]
VALUE = "(?:" + "|".join(p for _, p in VALUE_KINDS) + ")"
CORRECTION = (r"(?:actually|(?:no|nope)(?= ?,| (?:wait|actually|sorry)\b)|wait|sorry|oops|i mean|i meant|"
              r"or rather|rather)")
SELF_CORRECTION = re.compile(
    rf"(?i)(?<![^\s(])({VALUE})(?!\w)( ?[,.] ?(?:{CORRECTION}\b(?: ?[,.])? ?)+)"
    rf"(?:make (?:it|that) |(?:let's say|say) )?"
    rf"(?<![\w$])({VALUE})(?!\w)(?=\s*(?:[.!?;](?!\w)|$|\n|,\s*$))")
# "He told me 9 am. No, 10 am.": the first value is what someone else said.
REPORTED = re.compile(r"(?i)\b(?:says|said|told|tells|asked|asks|thought|thinks|(?:they|people|you|everyone) (?:say|think)|"
                      r"expects|expected|promised|claims|claimed|believes|believed|quotes|quoted|shows|showed|wrote|"
                      r"heard|assumed|guessed|according|supposed|reads?|mentions?|mentioned|states?|stated|lists?|listed|"
                      r"estimates?|estimated)\b")
# "Meet at 3 pm. Actually, 4 pm.": the speaker's own plan. In any other statement
# ("the poster gives 5 pm. Actually, 6 pm.") the second value may contradict a source.
OWN_PLAN = re.compile(r"(?i)\b(?:i|we|you|it|let's|is|are|was|were|will|can|could|should|would|must|"
                      r"starts?|begins?|ends?|opens?|closes?|leaves?|arrives?|"
                      + "|".join(sorted(IMPERATIVES)) + r")\b|'(?:s|re|ll|m)\b|^\W*\w+ (?:at|on) ")
# "I can't do Monday, sorry. Tuesday?": dropping Monday would turn it around.
NEGATION = re.compile(r"(?i)\b(?:not|never|no|none|except|without|neither|nor|cannot|instead|unless|busy|away|"
                      r"unavailable)\b|n't\b")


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
    # a correction). "It's 5 pm. Actually, it's 6 pm" contradicts someone, and
    # "change it to 6 pm" can be a request, so neither is in the pattern.
    # Left alone, the correction word still sends it to Claude.
    def fix(m):
        first, between, second = m.group(1), m.group(2).lower(), m.group(3)
        before = m.string[max(0, m.start() - LOOK_BACK):m.start()]
        kind = _kind(first)
        if kind != _kind(second) or NEGATION.search(_clause(before)) or REPORTED.search(_clause(before)):
            return m.group(0)
        if _prev_word(before) in ("or", "and", "to"):
            return m.group(0)  # "Tuesday or Wednesday, actually Friday": a choice
        # "one hundred, sorry, fifty", "555 1234, sorry, 1235": only a part of
        # a longer number was matched.
        if _is_number(_prev_token(before)) and re.search(r"\w $", before):
            return m.group(0)
        if kind == "number" and len(first) > 3 and first.isdigit() and len(second) < len(first):
            return m.group(0)
        if "." in between and not OWN_PLAN.search(_clause(before)):
            return m.group(0)
        # "Not today. Sorry. Tomorrow." apologizes.
        if "." in between and ("sorry" in between or m.string[m.end():m.end() + 2].strip().startswith("?")):
            return m.group(0)
        return second
    return SELF_CORRECTION.sub(fix, text)


# --- Fillers ---------------------------------------------------------------

# "She's, like, a doctor at the hospital": an article or number, then at most
# three words. The word "one" is not here: "he was, like, one second".
DESCRIBES = re.compile(rf"(?i)\s*(?:a|an|the|my|\d+|{'|'.join(sorted(NUMBER_WORDS - {'one'}))})\b(?: [\w'-]+){{1,3}}?"
                       rf"(?:\s*(?:[.!?,;]|$)|\s+(?:{_GOES_ON}|and|or|but|that|who|which|when|because|today|yesterday)\b)")
# "It was, like, really slow", but not "really no thanks" or "so he quit".
DESCRIBES_HOW = re.compile(r"(?i:\s*(?:so|really|very|super|totally|pretty|completely|too)) ([a-z]+)\b ?([a-z]*)")


def _describes(after):
    how = DESCRIBES_HOW.match(after)
    if how:
        return not (opens_clause(how.group(1)) or has_verb([how.group(2)]))
    phrase = DESCRIBES.match(after)
    return bool(phrase) and not has_verb(_sentence_words(after)) and not (
        SUBJECTS | {"me", "him", "us", "them"}) & set(_sentence_words(phrase.group(0)))


def _like_may_matter(before, after):
    """", like," can open a quote ("she was, like, no way") or be the verb
    ("would you, like, some tea")."""
    word, following = _prev_word(before), _next_word(after)
    if re.search(r"(?i)(?:\b(?:would|do|does|did|don't|doesn't|didn't)(?: (?:i|you|we|they|he|she|it))?|'d)$", before):
        return True
    if word in SUBJECTS and following in DETERMINERS | {"a", "an", "to", "it", "him", "them", "some"}:
        return True
    if word in ("is", "are", "am", "was", "were") or word != "let's" and re.search(r"'(?:s|m|re)$", word):
        return not _describes(after)
    return False


def _discourse_fillers(text):
    """Remove fillers only where they are plainly asides. Returns (text, sure)."""
    sure = True

    def aside(m):  # ", like," / ", basically," / ", you know," inside a sentence
        nonlocal sure
        before, after = text[max(0, m.start() - LOOK_BACK):m.start()], text[m.end():m.end() + 60]
        gap = _filler_gap(before, after)
        if re.fullmatch(r"(?i)\s*(?:so|well|okay|ok|yeah|yes|no|now) ?", _clause(before)):
            return ", " + EDIT
        if "like" in m.group(0).lower() and _like_may_matter(before, after):
            gap = None
        # After a noun or number the comma may separate items or clauses.
        if gap == "," and _prev_word(before) not in SELDOM_ENDS | OBJECTS:
            gap = "," if _next_word(after) in ("and", "but", "because", "so") else None
        if gap is None:
            sure = False
            return m.group(0)
        return gap + " " + EDIT

    def closing(m):  # ", you know." But "you know?" asks something.
        nonlocal sure
        clause = _clause(text[max(0, m.start() - LOOK_BACK):m.start()])
        if text[m.end():m.end() + 2].strip().startswith("?") or OPENS_CLAUSE.search(clause):
            sure = False
            return m.group(0)
        return EDIT

    def opening(m):  # "You know, ..." / "Like, ..." / "Basically, ..."
        nonlocal sure
        rest = re.split(r"[.!?]", text[m.end():m.end() + LOOK_BACK])[0].split()
        # "You know, right?", "Like, comment and subscribe."
        if len(rest) < 3 or re.match(r"(?i)(?:and|but|or|right|don't|do|because|comment|share|subscribe|follow)\b",
                                     rest[0]):
            sure = False
            return m.group(0)
        return m.group(1) + (m.group(2) or "") + EDIT

    text = re.sub(r"(?i) ?, ?(?:basically|literally|you know|like) ?, ?", aside, text)
    text = re.sub(r"(?i) ?, ?you know(?=\s*(?:[.!?]|$))", closing, text)
    text = re.sub(r"(?i)(^|[.!?]\s|\n)(so,? )?(?:you know|like|basically|literally), ", opening, text)
    text = re.sub(r"(?i)(, )(so,? )(?:basically|literally), ", opening, text)
    return text, sure


# --- Lists -----------------------------------------------------------------

LIST_NOUNS = (r"\b(?:things|items|steps|points|reasons|tasks|options|ideas|priorities|goals|issues|"
              r"questions|problems|changes|bugs|features|todos?|to-dos?|agenda|list|following)\b")
CLAUSE_START = r"(?i)(?:^|[.,:;?!\n])\s*(?:and |then |and then )?$"


# After a list these plainly leave it. Other sentences may belong to the last item.
CLOSING = re.compile(r"(?i)(?:please )?let (?:me|us) know|thanks|thank you|cheers|best|regards|sorry|hope|looking forward|"
                     r"that's (?:all|it)")
REQUEST_AFTER_LIST = re.compile(r"(?i)(?:please|let me|let us|let's|(?:can|could|would|will|do|does|did|is|are|should|what|"
                                r"when|where|who|why|how|which)\b[^.!?\n]*\?)")
ABOUT_THE_ITEM = re.compile(r"(?i)\b(?:he|him|she|her|it|they|them)\b")


def _leaves_the_list(rest):
    """"Can you do this today?", but not "Please ask him" or "When it asks, click yes"."""
    sentence = re.split(r"(?<=[.!?])\s|\n", rest)[0]
    return bool(CLOSING.match(rest) or REQUEST_AFTER_LIST.match(sentence) and not ABOUT_THE_ITEM.search(sentence))


def _trim_item(item):
    """Drop the separators around an item, but not the marks of "-5", ".5" or "U.S."."""
    item = item.lstrip(" ,:;\n")
    item = re.sub(r"^(?:[.-]+(?![\w.]|$))[\s,.:;-]*", "", item).rstrip(" ,;\n")
    item = re.sub(r"(?i)[ ,;.]*\band$", "", item).rstrip(" ,;\n")
    return item if re.search(r"\b\w\.\w\.$", item) else item.rstrip(".")


def _bullets(text):
    """"Bullet point, walking boots. Bullet point, rain jackets.": (text, state) as in _lists."""
    marks = list(re.finditer(r"(?i)(?:^|(?<=[.!?:,;\n]))\s*(?:(?:next|new) )?bullet(?: point)?[,.:]\s+", text))
    if len(marks) < 2:
        return text, "none"
    items = [text[a.end():b.start()] for a, b in zip(marks, marks[1:])] + [text[marks[-1].end():]]
    # Where the last one ends is a guess when more follows.
    if any(re.search(r"[.!?]\s+\S|\n\s*\S", item) or not _trim_item(item) for item in items):
        return text, "unsure"
    pre = text[:marks[0].start()].rstrip(" ,.;:\n")
    lines = ["- " + _capitalize(_trim_item(item), 0) for item in items]
    return "\n".join(([pre + (":" if pre[-1].isalnum() else "")] if pre else []) + lines), "done"


def _digit_list(text):
    """"Things to do: 1, buy milk, 2, call Bob": counted in digits."""
    noun = re.search(LIST_NOUNS, text, re.I)
    if not noun:
        return False
    rest = text[noun.end():]

    def counted(before):
        found = list(re.finditer(before + r"(\d{1,2})(?![\w:%/-]|[.,]\d)", rest))
        numbers = [int(m.group(1)) for m in found]
        return found if numbers[:2] == [1, 2] and numbers == list(range(1, len(numbers) + 1)) else None

    if counted(r"[,.:;] ?"):
        return True
    bare = counted(r"(?:^|(?<=[^\W\d]|[,.:;?!])) ")  # "1 open it 2 close it"
    if not bare:
        return False
    # Not "bugs 1 and 2", "1 week and 2 days" or "step 1 is done, step 2 is not".
    between = rest[bare[0].end():bare[1].start()]
    labels = [_prev_word(rest[:m.start(1)]) for m in bare[:2]]
    return labels[0] != labels[1] and not re.fullmatch(r" ?(?:\w+ )?(?:and|or|to)(?: \w+)?", between)


def _lists(text):
    """Counted items with a clear lead-in become a numbered list.

    Returns (text, state): "done", "none", or "unsure" (counting words that
    may or may not be a list, so Claude decides).
    """
    unsure = _digit_list(text) or bool(re.search(r"(?i)\bnext (?:point|item|bullet)\b", text))
    for family in (NUMBERS, ORDINALS):
        markers = [(m.start(), m.end(), family[m.group(2).lower()])
                   for m in re.finditer(rf"(?i)(?<![\w'-])(number\s+)?({'|'.join(family)})(?![\w'-])", text)]
        firsts = [i for i, mk in enumerate(markers) if mk[2] == 1]
        if not firsts:
            continue
        run = markers[firsts[0]:]
        if len(run) < 2 or all(mk[2] == 1 for mk in run):  # "we need one, no one has it"
            continue
        if [mk[2] for mk in run] != list(range(1, len(run) + 1)):
            unsure = True  # extra or out-of-order counting words
            continue
        # "Hold on a second", "for the first": a marker starts a clause.
        if not all(re.search(CLAUSE_START, text[max(0, mk[0] - 20):mk[0]]) for mk in run):
            unsure = True
            continue
        pre = text[: run[0][0]].rstrip()
        items = [text[a[1]:b[0]] for a, b in zip(run, run[1:])]
        tail = text[run[-1][1]:]
        end = None
        for end in re.finditer(r"[.!?](?=\s|$)|\n", tail):
            kind = _full_stop(tail, end.start()) if end.group(0) == "." and tail[end.end():].strip() else "yes"
            if kind != "no":
                break
            end = None
        else:
            kind = "yes"
        if kind == "maybe":  # "call the U.S. office", "plan B. Let me know"
            unsure = True
            continue
        items.append(tail[: end.start() + (end.group(0) in "!?")] if end else tail)
        rest = tail[end.end():].strip() if end else ""
        items = [_trim_item(it) for it in items]
        # Only clear lists: markers said as their own words ("one, milk") with a
        # lead-in, or "first, ... second, ...", or a lead-in that states the count.
        marked = all(re.match(r"\s*[,.:]", text[mk[1]:mk[1] + 5]) for mk in run)
        lead_in = bool(re.search(LIST_NOUNS, pre, re.I)) or pre.endswith(":")
        stated = re.search(rf"(?i)\b({'|'.join(NUMBERS)}|\d{{1,9}})\s+(?:\w+\s+)?{LIST_NOUNS}", pre)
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
        # "One, a leak, was fixed.": a sentence about the item.
        if any(re.search(r", (?:[\w']+ed|" + "|".join(VERBS) + r")\b", it) for it in items):
            unsure = True
            continue
        # "Second, I shipped it. It took two hours.": still about the last item.
        if rest and not _leaves_the_list(rest):
            unsure = True
            continue
        # The end of the last item is a guess when other items hold several
        # sentences, or when only the last one goes on after a comma.
        several = any(re.search(r"[.!?]\s+\S", it) for it in items[:-1])
        if (several and rest) or ("," in items[-1] and not any("," in it for it in items[:-1])):
            unsure = True
            continue
        lines = [f"{i}. {_capitalize(it, 0)}" for i, it in enumerate(items, 1)]
        # "The release is ready. First, ...": that sentence is no heading.
        heading = re.search(LIST_NOUNS, _clause(pre), re.I) or not pre.endswith(".")
        if pre and pre[-1] not in "?!" and heading:
            pre = pre.rstrip(" ,.;:\n") + ":"
        out = (pre + "\n" if pre else "") + "\n".join(lines)
        return out + ("\n\n" + _capitalize(rest, 0) if rest else ""), "done"
    return text, "unsure" if unsure else "none"


# --- What still needs Claude -----------------------------------------------

BE_OR_AUX = AUXILIARIES | {"be", "been", "not", "to", "just"}
ORDINARY_BEFORE = BE_OR_AUX | SUBJECTS | {"that", "who", "what", "this", "there"}
VALUE_WORD = re.compile(rf"(?i)(?:\d.*|{DAYS}|{MONTHS}|today|tonight|tomorrow|{'|'.join(NUMBER_WORDS)}|"
                        r"no|not|make|it's|let's)")
# "They like never reply", "you like need to": a verb or adverb after "like"
# makes it a filler wherever it stands.
AFTER_FILLER_LIKE = {
    "need", "needs", "never", "really", "just", "have", "has", "had", "totally", "actually", "literally",
    "basically", "always", "already", "want", "wants", "should", "can", "can't", "could", "will", "won't", "would",
    "got", "get", "go", "went", "was", "were", "am", "are", "is", "did", "didn't", "do", "don't", "doesn't",
    "forgot", "said", "told", "made", "took", "saw", "thought", "lost", "broke", "came", "left", "ran", "sent",
    "spent", "built", "cannot", "may", "might", "must", "isn't", "aren't", "wasn't", "weren't", "couldn't",
    "wouldn't", "shouldn't", "haven't", "hasn't", "hadn't", "sat", "ate", "gave", "knew", "felt", "met", "paid", "kept",
    "began", "wrote", "heard", "stood", "held", "drove", "flew", "slept", "spoke", "bought", "brought", "caught", "taught",
    "won", "wore", "threw", "chose", "fell", "grew", "drew", "became", "super", "pretty", "very", "completely", "so",
    "kind", "sort", "five", "ten", "twenty"}
# "We like started late", but not "I like fried chicken".
PAST_AFTER_LIKE = re.compile(
    r"(?i) [a-z]+ed(?:$|[.,!?]| (?:the|a|an|my|our|your|his|her|their|this|that|it|him|them|me|us|you|to|in|on|at|with|for|"
    r"from|by|about|and|but|when|because|late|early|over|again|back|off|away|up|down|out|"
    r"yesterday|today|[a-z]+(?:ly|ing))\b)")
AFTER_ORDINARY_LIKE = {"this", "that", "these", "those", "last", "before"}
# After these words "like", "you know" and "kind of" are ordinary English.
LEGIT_BEFORE = {
    "like": {"i", "you", "we", "they", "he", "she", "people", "users", "would", "i'd", "we'd",
             "you'd", "they'd", "look", "looks", "looked", "looking", "seem", "seems", "seemed",
             "feel", "feels", "felt", "sound", "sounds", "sounded", "something", "anything",
             "nothing", "more", "less", "much", "don't", "doesn't", "didn't", "not", "really",
             "also", "things", "stuff", "dislike", "lot", "what", "exactly", "works", "acts", "behaves"},
    "you know": {"do", "did", "don't", "didn't", "if", "as", "would", "will", "let", "should",
                 "could", "can", "might", "whether", "that", "when", "how", "what", "so"},
    "kind of": {"what", "this", "that", "any", "some", "the", "a", "which", "same", "every",
                "these", "those", "one", "different", "right", "wrong", "other", "certain"},
}
LEGIT_BEFORE["sort of"] = LEGIT_BEFORE["kind of"]


def _ordinary_actually(before, after):
    return (_prev_word(before) in ORDINARY_BEFORE or bool(re.search(r"(?i)'(?:s|re|m|ll|ve|d|t) $", before))) \
        and not VALUE_WORD.fullmatch(_next_word(after))


def _ordinary_wait(before, after):
    prev, following = _prev_word(before), _next_word(after)
    if following in ("for", "until", "till"):
        return True
    if prev in ("the", "a", "long"):
        return following in ("time", "times", "list", "is", "was", "for")
    return prev in AUXILIARIES | {"to", "can't", "cannot", "couldn't", "won't", "don't", "just", "please", "i'll",
                                  "gonna", "gotta", "wanna", "we'll", "you'll", "they'll", "i'd", "we'd", "let's"}


def _ordinary_rather(before, after):
    return (_prev_word(before) in BE_OR_AUX | {"but", "a"} or bool(re.search(r"(?i)'d $", before))
            or _next_word(after) == "than") and _prev_word(before) != "or"


def _ordinary_sorry(before, after):
    # Nothing said yet, so nothing to correct.
    if not before.strip():
        return True
    apology = re.match(r"(?i) (?:for|about|that|if|i|we|to (?:hear|bother|keep|say|see|interrupt|be|ask|let|"
                       r"disturb|trouble|miss))\b(?! mean)", after)
    opens = before.rstrip()[-1] in ".!?\n"
    return bool(apology) and (opens or _prev_word(before) in {
        "i'm", "we're", "so", "am", "are", "very", "really", "be", "feel", "he's", "she's", "they're"})


ORDINARY = {"actually": _ordinary_actually, "wait": _ordinary_wait, "rather": _ordinary_rather,
            "sorry": _ordinary_sorry}


# "Meet at 3 no 4.", "the blue one, no the red one", "to John no Sarah".
NO_BETWEEN_TWO = re.compile(rf"(?i:(?<!\w){VALUE},?\.? no (?!one\b){VALUE}(?!\w))|"
                            r"(?i:(?:,|(?<![.!?,])(?<!\boh)(?<!\bso)) no (?:the|these|those|my|our|your)\b)|"
                            r"\b(?!I\b)[A-Z][\w']* no (?!I\b)[A-Z]")


def _has_self_correction(text):
    for m in re.finditer(r"(?i)\b(actually|wait|rather|sorry)\b", text):
        before, after = text[max(0, m.start() - LOOK_BACK):m.start()], text[m.end():m.end() + 60]
        word = m.group(1).lower()
        # Between commas or full stops these words stand apart, as a correction does.
        apart = re.match(r"\s*[,.;:!?-]", after) or re.search(r"[,;:.!?-]\s*$", before)
        if word == "rather" and re.match(r" than\b", after):
            continue  # "rename it, rather than delete it"
        if apart and word == "wait" and re.search(r"[.!?]\s*$|^$", before):
            apart = None  # "Wait for me."
        if word == "sorry":
            apart = None
        if apart or not ORDINARY[word](before, after):
            return True
    if re.search(r"(?i)\b(?:i mean|i meant|no wait|or rather|oops)\b", text):
        return True
    if re.search(r"(?i)(?<!\ba )(?<!\bthe )\bcorrection\b", text):
        return True
    # "No, no, that's fine."
    text = re.sub(r"(?i)((?:^|[.!?\n])\s*no)(?:, no)+,", r"\1,", text)
    if re.search(r"(?i)[\w.,] no [\w$]", text) and NO_BETWEEN_TWO.search(text):
        return True
    if re.search(r"(?i), ?(?:no|nope)(?: ?,|(?= (?:make|wait|actually|to|at|in|it's)\b))|, ?nope\b", text):
        return True
    # "Let's meet at 3... no, 4." and "Send it to John - no, Sarah."
    if re.search(rf"(?:\.\.|…| --?| –|—) ?(?i:no|nope),? (?:(?:to|at|on|in) )?(?:(?!I\b)[A-Z]|[$£€]?\d|(?i:{'|'.join(NUMBER_WORDS)}|today|tonight|tomorrow)\b)", text):
        return True
    # "Send it to John, no Sarah." But "I" and sentence words are not names.
    if re.search(rf", ?no (?:(?!I\b)[A-Z]|\d|(?!one\b)(?:{'|'.join(NUMBERS)})\b)", text):
        return True
    # "Send it to John. No, Sarah." After a question it is an answer.
    if re.search(r"[^?!.\s]\.\s+(?:No|Nope), ", text):
        return True
    return bool(re.search(r"(?i)[,.;:!?]\s*make that\b|, ?make it\b", text)
                or re.search(rf"(?i)[.!?]\s+make it (?:\d|{DAYS}\b|tomorrow\b)", text))


# "The poem needs work. Cut the last line.": something with sentences and lines that the reader can change.
A_TEXT = re.compile(
    r"(?i)\b(?:documents?|docs?|files?|readme|texts?|e-?mails?|mails?|messages?|letters?|notes?|reports?|essays?|articles?|"
    r"posts?|blogs?|drafts?|pages?|paragraphs?|sections?|chapters?|intro|introduction|conclusion|summary|headings?|"
    r"headlines?|titles?|captions?|footers?|headers?|descriptions?|comments?|poems?|songs?|lyrics|verses?|speech(?:es)?|"
    r"scripts?|slides?|decks?|presentations?|contracts?|agreements?|clauses?|proposals?|specs?|"
    r"(?<!door )(?<!zip )(?<!area )(?<!post )(?<!postal )(?<!access )(?<!entry )(?<!gate )(?<!pin )(?<!dress )(?<!booking )"
    r"(?<!discount )(?<!promo )code|functions?|methods?|"
    r"config|configuration|csv|json|yaml|html|css|columns?|spreadsheets?|query|queries|sql|commits?|prs?|pull requests?|"
    r"changelog|copy|transcripts?|prompts?|templates?|quotes?|bio|resume|cv|wiki|sentences?|wording|bullets?|logs?|"
    r"menu|agenda|recipe|invoice|list|newsletters?|press release|memos?|abstract|tweets?|story|stories|dialogue|chorus|"
    r"stanzas?|survey|statement|eulogy|tagline|flyer|invitation|jokes?|lines? of|[\w-]{1,60}\.[a-z]{2,4})\b")
# "Email the client" and "Text Mom" name no text.
SENDS = re.compile(r"(?:^|(?<=[.!?,] ))(?:(?i:please|then|and|also),? )?(?i:e-?mail|text|message|mail) "
                   r"(?=[A-Z]|(?:the|him|her|them|me|us|my|our|your)\b)")


def is_said_to_the_reader(text, start):
    """Is the "delete the last line" at `start` a request to change something, and not a command to this program?
    Yes after "please" or "you can", and when the sentence just before names a text. Otherwise only the meaning tells."""
    lead = text[:start].rstrip(" ,")
    if re.search(r"[\w']$", lead) and _prev_word(lead) in REQUEST_BEFORE:
        return True
    while lead:
        begins = _last_sentence(lead) or 0
        said = lead[begins:].strip(" .,!?")
        if not is_aside(said) and not ONLY_LEAD_WORDS.fullmatch(said) and not CUT_THE_LAST.fullmatch(said):
            return bool(A_TEXT.search(SENDS.sub("", lead[begins:])))
        lead = lead[:begins].rstrip()
    return False


CUT_THE_LAST = re.compile(rf"(?i)\b(?:{CUT_VERBS}|scrap|undo|ignore|disregard|erase|never ?mind|take back|take out|drop|"
                          rf"get rid of) {LAST_PART}\b")
UNDO_THAT = re.compile(r"(?i)\b(?:(?:scrap|undo|ignore|disregard|erase) that|take that back)\b")


def _has_edit_command(text):
    """Commands the rules never apply themselves. "Please delete the last line." asks the reader."""
    if re.search(r"(?i)\bnever ?mind\b", text):
        return True
    for m in list(UNDO_THAT.finditer(text)) + list(CUT_THE_LAST.finditer(text)):
        before = text[max(0, m.start() - 60):m.start()]
        asked = re.search(r"[\w']$", before.rstrip(" ,")) and _prev_word(before) in REQUEST_BEFORE
        goes_on = re.match(r"(?i)(?:drop|take|get rid|forget)\b", m.group()) and re.match(
            r"(?i) (?!(?:i|please|and|but|now|so|then)\b)\w", text[m.end():])
        if not asked and not goes_on:
            return True
    return False


def _has_filler(text):
    if re.search(r"(?i)\b(?:basically|literally|i guess)\b", text):
        return True
    for phrase, legit in LEGIT_BEFORE.items():
        for m in re.finditer(rf"(?i)\b{phrase}\b", text):
            before, after = text[max(0, m.start() - 60):m.start()], text[m.end():m.end() + 60]
            prev, following = _prev_word(before), _next_word(after)
            starts = not before.strip() or before.rstrip()[-1] in ".!?\n"
            if before.rstrip().endswith(","):
                return True
            if phrase == "like":
                if following in AFTER_FILLER_LIKE and prev != "would" and not prev.endswith("'d"):
                    return True
                if prev in ("i", "you", "we", "they") and PAST_AFTER_LIKE.match(after):
                    return True
                # "He like sat there", but "Does he like it?"
                if prev in ("he", "she", "it") and not re.search(
                        r"(?i)\b(?:do|does|did|would|will|might|may|can|could|should|must|doesn't|didn't|wouldn't|"
                        r"make|makes|made|let|help|helps)\b[^.!?]*$", before):
                    return True
                if following in AFTER_ORDINARY_LIKE:
                    continue
                # "tools like Slack", "a tool like Slack"
                name = re.match(rf" (?!I\b|(?i:{DAYS}|{MONTHS})\b)[A-Z]", after)
                if name and re.search(r"(?:[a-z]{3}s|\b[Aa]n? [a-z]+) $", before):
                    continue
            if prev in ("actually", "still", "always"):  # "I actually like it"
                prev = _prev_word(before.rstrip()[:-len(prev)])
            if starts or prev not in legit:
                return True
    return False


def _has_spoken_mark(text):
    pattern = (r"(?i)\b(comma|period|full stop|question mark|exclamation (?:mark|point)|colon|semicolon|"
               r"open quote|close quote|quote|unquote|dash|hyphen)\b")
    for m in re.finditer(pattern, text):
        before, after = text[max(0, m.start() - 60):m.start()], text[m.end():m.end() + 5]
        prev, word = _prev_word(before), m.group(1).lower()
        at_end = not after.strip(" .,!?\n")
        # The word itself, kept on purpose: "the trial period", "a comma".
        if word == "period":
            noun = prev in PERIOD_NOUN_BEFORE or re.search(
                r"(?i)\b(?:a|the|this|each|every|per|my|our|your) (?:(?:[\w-]+) (?:day|week|month|year)|time) $", before)
            if noun and not (prev in ("this", "that") and (at_end or re.match(r" [A-Z]", after))):
                continue
        elif prev in {"a", "an", "the"} | POSSESSIVES and not (at_end and word in MARKS):
            continue
        return True
    return False


def _leftover_flags(text):
    checks = (("ambiguous-cut", _has_edit_command), ("self-correction", _has_self_correction),
              ("discourse-filler", _has_filler), ("spoken-punctuation", _has_spoken_mark),
              ("spoken-case", lambda t: re.search(r"(?i)\b(?:all caps|capital|caps)\b", t)))
    return [name for name, found in checks if found(text)]


# --- Finish ----------------------------------------------------------------

def _tidy(text):
    """Space before punctuation, capitals at the start of the text and of each
    line, and the closing full stop. Everything else is left as Hex wrote it."""
    text = _squeeze(text)
    # "the ! flag" and "UPDATE ... WHERE" keep their spaces.
    text = re.sub(r"(?<=\w) (,(?=\s|$)|[.!?](?=$|\n| [A-Z]))", r"\1", text)
    text = re.sub(r"^[\s,;:.]+(?=[\s\w\"'(]|$)", lambda m: _opening_marks(m, text), text)
    text = "\n".join(_capitalize(line.lstrip(" ,"), 0) for line in text.split("\n"))
    # "variable i", "for i in range", "i or j": the letter, not the speaker.
    # No verb the speaker needs for "I" ends in a single "s" ("the letter i has a dot").
    text = re.sub(r"(?<![\w'\"./@-])(?<![Vv]ariable )(?<![Ii]ndex )(?<![Ll]etter )"
                  r"(?<![Ii]ncrement )(?<![Rr]eturn )(?<![Pp]rint )"
                  r"i(?='(?:m|d|ll|ve)\b| (?!(?:in|or|and|for|to|as|of|at|by|on|from|equals?|itself|plus|j|k|after|before|"
                  r"when|while|until|if|then|than|with|without|into|because|instead|again|here|inside|"
                  r"is|(?!(?:was|always|sometimes|perhaps)\b)[a-z]+[^s\W]s)\b)[a-z])", "I", text, flags=re.ASCII)
    text = text.strip()
    last = text.rsplit("\n", 1)[-1]
    ended = re.search(r"[.!?:,;…][\"')\]”’]*$", text[-10:])
    if (text and not ended and (text[-1].isalnum() or text[-1] in "%\"')]”’") and len(text.split()) > 2
            and not re.match(r"(?i)^(hey|hi|hello|dear)\b", last) and not re.match(r"(?:\d+\.|-) ", last)):
        text += "."
    return text


def _opening_marks(m, text):
    """Leading marks go, but not the dots of ".5", ".py" and "...well"."""
    marks, following = m.group(0), text[m.end():m.end() + 1]
    if marks.endswith("..."):
        return "..."
    return "." if marks.endswith(".") and following.isalnum() else ""


def clean(text):
    """Return (cleaned_text, flags). Flags mean: send to Claude instead."""
    original, flags = text, []

    def step(result, flag=None):
        out, sure = result if flag else (result, True)
        if not sure and flag not in flags:
            flags.append(flag)
        return _squeeze(_settle(out))

    text = _squeeze(MARKERS.sub("", text))
    # "Can you add a, um. A loading spinner": the pause got a full stop.
    text = re.sub(r"\b(a|an|the|my|our|your|their),? (?:um+|uh+|erm?)[.…,]+ (?i:\1) (?=[a-z])", r"\1 ", text)
    # The rules match straight apostrophes. The speaker's own style comes back at the end.
    curly = "’" in text
    text = re.sub(r"(?<=[A-Za-z])’(?=[A-Za-z])", "'", text)

    text = step(_remove_hesitations(text), "hesitation")
    # A word not in the dictionary is often a misheard word that only Claude
    # can repair from context.
    if unknown_words(text):
        flags.append("unknown-word")
    text = step(_remove_stutters(text), "repeat")
    text = step(_times(text))
    text = step(_apply_cuts(text), "ambiguous-cut")
    if re.search(r"[^\s.,!?;:…-]", original) and not re.search(r"[^\s.,!?;:…-]", text):
        if re.fullmatch(r"(?i)(?:\W*hm+)+\W*", original):
            return original, []  # "Hmm?" alone is the whole reply
        return "", []  # the speaker took everything back
    text = step(_apply_layout(text), "layout")
    text = step(_spoken_punctuation(text))
    text = step(_self_corrections(text))
    text = step(_discourse_fillers(text), "discourse-filler")
    # A removed filler can uncover a stutter: "the, you know, the report".
    text = step(_remove_stutters(text), "repeat")
    text, state = _bullets(text)
    if state == "none":
        text, state = _lists(text)
    if state == "unsure":
        flags.append("list")
    text = _tidy(text)
    flags += [flag for flag in _leftover_flags(text) if flag not in flags]
    if curly:
        text = re.sub(r"(?<=[A-Za-z])'(?=[A-Za-z])", "’", text)
    if not text:
        return original, flags + ["empty"]
    return text, flags


if __name__ == "__main__":
    cleaned, why = clean(sys.stdin.buffer.read().decode("utf-8", "replace"))
    print(json.dumps({"text": cleaned, "flags": why}))
