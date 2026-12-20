"""Run from the repository root: python3 -m unittest discover -s tests"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import unittest

from cleanup_rules import clean


class RulesOnly(unittest.TestCase):
    """Dictations the rules must fully handle, with the exact expected text."""

    def check(self, raw, expected):
        out, flags = clean(raw)
        self.assertEqual(flags, [], f"unexpected flags for {raw!r}")
        self.assertEqual(out, expected)

    def test_hesitation_fillers(self):
        self.check("Um, can you check this?", "Can you check this?")
        self.check("So, uh, the deploy is done.", "So, the deploy is done.")

    def test_stutter(self):
        self.check("Let's ship the the PR.", "Let's ship the PR.")

    def test_legit_double_kept(self):
        self.check("He had had enough.", "He had had enough.")

    def test_cut_that_as_its_own_sentence(self):
        self.check(
            "The pricing page is confusing. Cut that. The onboarding needs a new screen.",
            "The onboarding needs a new screen.",
        )

    def test_cut_that_keeps_earlier_sentences(self):
        self.check(
            "Ship it Monday. Tell the team. No, scratch that. Email the client.",
            "Ship it Monday. Email the client.",
        )

    def test_cut_that_mid_sentence(self):
        self.check(
            "The flow needs a new screen, no, cut that, it needs a launch plan.",
            "It needs a launch plan.",
        )

    def test_new_paragraph(self):
        self.check("Hey Sarah, new paragraph. Can you send the report?",
                   "Hey Sarah,\n\nCan you send the report?")

    def test_times(self):
        self.check("Let's meet at three pm on Tuesday.", "Let's meet at 3 pm on Tuesday.")

    def test_time_ending_a_sentence_keeps_its_full_stop(self):
        self.check("The call is at 3 pm. Bring your notes.", "The call is at 3 pm. Bring your notes.")
        self.check("Meet at 9 a.m. Bring coffee.", "Meet at 9 am. Bring coffee.")

    def test_spaced_digit_times(self):
        self.check("Let's meet at 3 p. M. on Friday.", "Let's meet at 3 pm on Friday.")
        self.check("The call is at 10:30 A.M.", "The call is at 10:30 am.")

    def test_inflected_words_are_known(self):
        self.check("Users are dropping off and the emails planned earlier failed.",
                   "Users are dropping off and the emails planned earlier failed.")

    def test_long_dictation_without_other_issues(self):
        text = ("We finished the migration yesterday and the dashboards look fine. "
                "Please check the error rates this afternoon and tell the team if anything "
                "looks wrong before the release goes out on Friday morning.")
        self.check(text, text)

    def test_clean_text_unchanged(self):
        self.check("Can you send me the report?", "Can you send me the report?")

    # Self-corrections between two values of the same kind keep the second.
    def test_time_correction(self):
        self.check("Let's meet at three pm, actually no, make it four pm.", "Let's meet at 4 pm.")

    def test_day_and_money_corrections(self):
        self.check("Send it Monday, no, Tuesday.", "Send it Tuesday.")
        self.check("The budget is $20, sorry, $25.", "The budget is $25.")

    # Spoken punctuation.
    def test_spoken_question_mark(self):
        self.check("Can you send it by Friday question mark", "Can you send it by Friday?")

    def test_spoken_mark_after_hex_punctuated(self):
        # Hex often adds its own "?" around the spoken words.
        self.check("Can you send it by Friday question mark?", "Can you send it by Friday?")
        self.check("Can you send it by Friday? Question mark.", "Can you send it by Friday?")

    def test_cut_that_without_punctuation(self):
        self.check("The pricing page is confusing. Cut that the onboarding needs a new screen.",
                   "The onboarding needs a new screen.")

    def test_spoken_comma_and_period(self):
        self.check("Thanks comma see you soon full stop", "Thanks, see you soon.")

    def test_period_as_a_noun_is_kept(self):
        self.check("The trial period ends Friday.", "The trial period ends Friday.")

    # Fillers that are plainly asides.
    def test_filler_asides(self):
        self.check("We should ship it tomorrow, you know.", "We should ship it tomorrow.")
        self.check("Basically, the build is green.", "The build is green.")

    def test_like_as_a_verb_is_kept(self):
        self.check("I like the new design.", "I like the new design.")
        self.check("Do you know the answer?", "Do you know the answer?")

    # Counted lists with a clear lead-in.
    def test_list_after_a_lead_in(self):
        self.check("Things to buy, one, milk, two, eggs, three, bread.",
                   "Things to buy:\n1. Milk\n2. Eggs\n3. Bread")

    def test_list_with_marked_ordinals(self):
        self.check("First, fix the login. Second, ship the release.",
                   "1. Fix the login\n2. Ship the release")


class SentToClaude(unittest.TestCase):
    """Dictations that need judgment must be flagged, so Claude cleans them."""

    def flagged(self, raw, flag):
        _, flags = clean(raw)
        self.assertIn(flag, flags, f"{raw!r} should be flagged {flag}")

    def test_correction_between_different_kinds(self):
        self.flagged("Let's meet at 3 pm, actually tomorrow.", "self-correction")

    def test_filler_that_is_not_an_aside(self):
        self.flagged("It was like really slow.", "discourse-filler")

    def test_filler_like_before_a_verb(self):
        self.flagged("We should like ship it tomorrow.", "discourse-filler")

    def test_unmarked_list_goes_to_claude(self):
        self.flagged("Things to buy one milk two eggs three bread.", "list")

    def test_counting_words_that_are_not_a_list(self):
        self.flagged("I have one dog and two cats.", "list")

    def test_stated_count_does_not_match(self):
        # The original Haiku failure: "four things" but only two items said.
        self.flagged("It needs four things: one, a strategy. Two, execution.", "list")

    def test_period_mid_sentence(self):
        self.flagged("Send it period thanks", "spoken-punctuation")

    def test_instruction_not_a_cut_command(self):
        self.flagged("Please remove that line from the config file.", "ambiguous-cut")

    def test_new_line_inside_a_sentence(self):
        self.flagged("Add a new line to the CSV export.", "ambiguous-layout")

    def test_misheard_word_from_the_real_failure(self):
        # Hex heard "actually no" as "Chulino": rules can't repair it, Claude can.
        self.flagged("Let's meet at 3 p. M. Chulino, make it 4 p. M.", "unknown-word")



class NeverRewrittenWrongly(unittest.TestCase):
    """Ordinary English that looks like a rule: sent to Claude, or left as said.
    These are the review's failing inputs."""

    CASES = [
        "Can you delete that? We don't need it",
        "Please remove that. It is broken",
        "Thanks for the update. Remove that. We shipped it",
        "We should like everyone here",
        "Kids could like dogs more than cats",
        "We need to like each other",
        "Tuesday or Wednesday, actually Friday",
        "Pick Monday or Tuesday, actually Friday works",
        "The meeting is at 3 pm, no 4 pm works too",
        "The answer is 4, no 5 is wrong",
        "Choose option 2 no 3 is fine",
        "Version 2 no 3 of the app",
        "The ideas from one team and two teams",
        "Number one priority is safety number two is cost",
        "Ideas: one is good, two is bad",
        "I have two things to say one is that I love you two is that I hate you",
        "Their period Monday ended",
        "Basically means fundamentally",
        "Basically is an adverb",
        # Second review.
        "We can't forget that the deadline is Friday",
        "I cut that. Then I glued it",
        "We'll scratch that the plan failed",
        "The draft is bad. Let's scratch that. We start over",
        "Use a 5 mm drill bit",
        "Take him to the ER now",
        "Call nine one one",
        "My PIN is four four two",
        "Knock knock who is there",
        "It's been a tough period",
        "Math is in fourth period",
        "My colon hurts",
        "The doctor checked his colon",
        "There is a big question mark over his job",
        "Which one am I supposed to pick",
        "We need one, no one on the team has it",
        "Deliveries Monday, no Tuesday",
        "We need fruit, like, apples and pears",
        # Mutation testing.
        "Check your comma",
        "Call ER now",
    ]

    def test_cases(self):
        for raw in self.CASES:
            with self.subTest(raw=raw):
                out, flags = clean(raw)
                if not flags:
                    self.assertEqual(out.rstrip("."), raw.rstrip("."))


if __name__ == "__main__":
    unittest.main()
