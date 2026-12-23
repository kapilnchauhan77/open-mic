"""Speed limits of the rules. Not part of test_cleanup_rules.py, which every
install runs: a busy Mac must not stop an install."""
import os
import sys
import time
import unittest

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
sys.path.insert(0, SRC)
from cleanup_rules import clean


class Limits(unittest.TestCase):
    def test_every_rule_is_linear(self):
        cases = {
            "spaces": "a" + " " * 5000 + "b",
            "newlines": "a" + "\n" * 5000 + "b",
            "apostrophes": "a" + "'" * 2000 + "b",
            "contractions": "a'" * 2000,
            "commas": "a" + "," * 2000 + "b",
            "spaced commas": "a" + " ," * 2000 + " b",
            "stops": "a" + "." * 2000 + "b",
            "spaced stops": "a" + " ." * 2000 + " b",
            "words": "we went to the store and bought red things " * 334,
            "one long word": "a" * 5000,
            "digits": "1" * 5000,
            "money": "$" + "1," * 2500,
            "correction words": "It is 3 pm, " + "wait sorry " * 30 + "let us go now",
            "more correction words": "Let's do Monday, " + "I mean actually " * 1000 + "I do not know",
            "corrections": "3 pm, sorry, " * 1000,
            "spoken commas": "we saw red comma " * 700,
            "hesitations": "um, " * 3000 + "ok",
            "stutters": "the " * 3000,
            "comma stutters": "the, " * 3000,
            "cuts": "The page is slow. Cut that. " * 300,
            "cut leads": "no " * 3000 + "cut that",
            "layout": "New line. " * 1000,
            "asides": "we, you know, " * 1000,
            "counting": "Things to do: one, milk, two, eggs. " * 300,
            "likes": "like " * 3000,
            "plain no": "three no four no " * 700,
            "described": "she was, like, " * 1000,
            "dotted times": "Monday at 3 p.m. " * 1000,
            "marks as nouns": "fix comma errors " * 900,
            "all marks spoken": "eggs comma milk " * 1500 + "full stop",
            "hesitations after objects": "I told you that, um, " * 1000,
            "named sounds": "there is um in " * 1000,
        }
        for name, text in cases.items():
            with self.subTest(name):
                spent = []
                for part in (text[:len(text) // 2], text):
                    started = time.process_time()
                    clean(part)
                    spent.append(time.process_time() - started)
                # Twice the text takes twice as long, or four times if a rule is quadratic. Under 1 s is always fine.
                self.assertLess(spent[1], max(1.0, 3 * spent[0]))


if __name__ == "__main__":
    unittest.main()
