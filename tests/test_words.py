"""The shipped word list, src/base-words.txt."""
import os
import re
import sys
import unittest
from unittest import mock

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
sys.path.insert(0, SRC)
import cleanup_rules  # noqa: E402

BASE = os.path.join(SRC, "base-words.txt")
STARTER = os.path.join(SRC, "known-words.txt")

COMMON = """
    began became paid women feet larger largest closest safer hasn't boxes mom goodbye
    database metadata filename screenshot url api iphone blog podcast playlist internet
    offline timeline checklist brainstorm coworker roadmap voicemail timezone debug
    refactor repo plugin popup widget webhook workflow chatgpt
    gonna wanna gotta kinda lemme dunno haha congrats
""".split()

# Likely speech-recognition errors and misspellings: these must reach Claude.
WRONG = """
    recieve seperate definately occurance reciept thiers adress calandar tommorow goverment
    enviroment neccessary publically occassion accomodate wierd beleive acheive existance
    independant succesful alot kubernetties githab posgres reposatory deploymint
    webhock dashbord databse
""".split()


def sections():
    """[(line number, word), ...] for each "#" comment block of the list."""
    out = [[]]
    with open(BASE, encoding="utf-8") as f:
        for number, line in enumerate(f.read().split("\n"), 1):
            if line.startswith("#"):
                out.append([])
            elif line:
                out[-1].append((number, line))
    return [s for s in out if s]


def words():
    return [word for section in sections() for _, word in section]


class WordList(unittest.TestCase):
    def test_every_line_is_a_comment_a_blank_or_one_lowercase_word(self):
        bad = [(n, w) for s in sections() for n, w in s if not re.fullmatch(r"[a-z]+(?:'[a-z]+)*", w)]
        self.assertEqual(bad, [])
        self.assertTrue(1000 <= len(words()) <= 2500, len(words()))

    def test_each_section_is_sorted(self):
        for section in sections():
            listed = [w for _, w in section]
            self.assertEqual(listed, sorted(listed), "section at line %d" % section[0][0])

    def test_no_duplicates(self):
        seen = words()
        self.assertEqual(sorted({w for w in seen if seen.count(w) > 1}), [])

    def test_no_word_the_macos_list_and_suffix_rules_already_reach(self):
        with open("/usr/share/dict/words", encoding="utf-8") as f:
            system = {line.strip().lower() for line in f}
        with mock.patch.object(cleanup_rules, "DICTIONARY", system), \
                mock.patch.object(cleanup_rules, "EXTRA_KNOWN", set()):
            self.assertEqual([w for w in words() if cleanup_rules.is_known(w)], [])

    def test_common_words_are_known(self):
        self.assertGreaterEqual(len(COMMON), 40)
        self.assertEqual([w for w in COMMON if not cleanup_rules.is_known(w)], [])

    def test_mishearings_and_misspellings_are_not_known(self):
        self.assertGreaterEqual(len(WRONG), 30)
        self.assertEqual([w for w in WRONG if cleanup_rules.is_known(w)], [])

    def test_user_file_starts_with_no_words(self):
        with open(STARTER, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertTrue(lines)
        self.assertEqual([line for line in lines if line and not line.startswith("#")], [])


if __name__ == "__main__":
    unittest.main()
