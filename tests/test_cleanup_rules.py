"""Run from the repository root: python3 -m unittest discover -s tests"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
sys.path.insert(0, SRC)
import unittest
from unittest import mock

import cleanup_rules
from cleanup_rules import clean


def rules(raw):
    """clean() with the unknown-word check off. That check sends a dictation to
    Claude and so hides what the rewriting rules would have done to it."""
    with mock.patch.object(cleanup_rules, "unknown_words", lambda text: []):
        return clean(raw)


class RemarksAndCommands(unittest.TestCase):
    def test_a_remark_before_a_command_is_not_taken_for_the_sentence(self):
        for remark in ("Oh shoot,", "Oh crap,", "Damn it,", "Oh my god,", "Oh man,", "One second,", "Let me see,", "Sorry about that,",
                       "My apologies,", "Oh shoot.", "The date is wrong.", "These numbers are wrong.", "Too formal.",
                       "I don't like that.", "I mixed up the days.", "I misread that.", "Let me check.", "Give me a second.",
                       "No it isn't.", "It's not Monday.", "Terrible sentence.", "That's an old figure."):
            text, flags = rules(f"The office is closed. The kickoff is on Monday. {remark} Scratch that. "
                                "We will have lunch at the new place.".replace(", Scratch", ", scratch"))
            self.assertEqual(flags, ["ambiguous-cut"], remark)
            self.assertIn("kickoff", text)

    def test_what_follows_a_command_shows_which_sentence_was_meant(self):
        for remark in ("Change of plans, scratch that.", "My fault, scratch that.", "Stop it. Scratch that.", "They moved it. Scratch that.",
                       "I need to double check that. Scratch that.", "Let me check the calendar real quick. Scratch that.",
                       "Tom just told me it moved. Scratch that.", "The date is old. Scratch that."):
            self.assertEqual(rules(f"The launch is in March. {remark} The launch is in April this year.")[1], ["ambiguous-cut"], remark)
        for said, expected in (
                ("The report is ready for review. We should hire two people. Scratch that. We should hire three people this year.",
                 "The report is ready for review. We should hire three people this year."),
                ("The report is ready for review. The dog barked. Scratch that. Email the client.",
                 "The report is ready for review. Email the client.")):
            self.assertEqual(rules(said), (expected, []))

    def test_a_hesitation_inside_a_command_leaves_no_comma(self):
        for said, command in (("Scratch the last, uh, sentence.", "Scratch the last sentence."), ("Erase, um, that.", "Erase that."),
                              ("Take, um, that back.", "Take that back."), ("Delete, um, my last sentence.", "Delete my last sentence."),
                              ("Delete the last five sentences.", "Delete the last five sentences.")):
            self.assertEqual(rules(f"The office is closed. {said} We will have lunch at the new place."),
                             (f"The office is closed. {command} We will have lunch at the new place.", ["ambiguous-cut"]))

    def test_clear_sentences_are_not_sent_to_a_model(self):
        for said, expected in (
                ("Why is it, um, not working?", "Why is it not working?"),
                ("Please remove, um, the last slide.", "Please remove the last slide."),
                ("How are you, um, doing today", "How are you doing today."),
                ("Where are you, um, going this weekend.", "Where are you going this weekend."),
                ("It's not, um, just the money.", "It's not just the money."),
                ("I called Tom comma and he said yes.", "I called Tom, and he said yes."),
                ("The call is on Friday and is at 3 p.m. Okay, talk soon.", "The call is on Friday and is at 3 p.m. Okay, talk soon."),
                ("I paid the return, new line, number three is next.", "I paid the return,\nNumber three is next.")):
            self.assertEqual(rules(said), (expected, []))
        self.assertEqual(rules("The number is not, um, just a second, it is 42."),
                         ("The number is not, just a second, it is 42.", ["hesitation"]))
        self.assertEqual(rules("I pressed Alt comma and it opened the menu.")[1], ["spoken-punctuation"])
        self.assertEqual(rules("How are you, um, checking in about the invoice."),
                         ("How are you, checking in about the invoice.", ["hesitation"]))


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
        self.flagged("Remove that line from the config file.", "ambiguous-cut")

    def test_new_line_inside_a_sentence(self):
        self.flagged("Add a new line to the CSV export.", "layout")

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


class Corrected(unittest.TestCase):
    """Handled by the rules alone, with the exact text to paste."""

    def table(self, cases):
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(rules(raw), (expected, []))

    def same(self, *cases):
        self.table([(raw, raw) for raw in cases])

    # Stutters (RT1, RT2).
    def test_stutters_are_collapsed(self):
        self.table([
            ("Can you check the, the logs?", "Can you check the logs?"),
            ("The the the build is green.", "The build is green."),
            ("Send a a report to my, my boss.", "Send a report to my boss."),
            ("I I think we we should wait for Sam.", "I think we should wait for Sam."),
            ("Well, I, I'm not sure.", "Well, I'm not sure."),
            ("I I'm not sure.", "I'm not sure."),
            ("We, we're not ready.", "We're not ready."),
            ("So can can you check it?", "So can you check it?"),
            ("It works and and it is fast.", "It works and it is fast."),
        ])

    def test_words_doubled_on_purpose_are_kept(self):
        self.same(
            "My name is Anna, A N N A.",
            "The code is B B C.",
            "The code is A A B.",
            "We have an A A meeting.",
            "She has twenty twenty vision.",
            "It was a long, long time.",
            "If you can't find it, it's in the drawer.",
            "Thank you, you're the best.",
            "So do I, I'm sure.",
            "If you ask IT, it will take a week.",
            "Yes, yes, that is very, very good.",
            "The food was so so.",
        )

    # Cuts (RT5, RT17, RT18, MS1).
    def test_cut_with_a_lead_word(self):
        for lead in ("Actually, cut that", "Sorry, scratch that", "Yeah, scratch that",
                     "Alright, cut that", "You know what, cut that", "Oh, sorry, scratch that"):
            raw = f"The pricing page is confusing. {lead}. The onboarding needs a new screen."
            self.table([(raw, "The onboarding needs a new screen.")])

    def test_cut_finds_the_start_of_the_sentence(self):
        self.table([
            ("Talk to Dr. Smith about it. Scratch that. Email the client.", "Email the client."),
            ("Let's meet at 3 p. M. on Friday. Cut that. Let's meet on Monday.", "Let's meet on Monday."),
            ("Is it done? No. Email the client. Scratch that. Call them.", "Is it done? No. Call them."),
            ("Email the client. Scratch that, please. Call them.", "Call them."),
            ("Hi Sam, new paragraph. The report is late. Scratch that. The report is on time.",
             "Hi Sam,\n\nThe report is on time."),
        ])

    # Hesitations (RT6, RT7, RT8, RT14).
    def test_hesitations_go(self):
        self.table([
            ("Can you send the uh report to Mark?", "Can you send the report to Mark?"),
            ("Send it to um Mark tomorrow.", "Send it to Mark tomorrow."),
            ("Send the, um, report to Mark.", "Send the report to Mark."),
            ("We have 5 um people coming.", "We have 5 people coming."),
            ("Can you send the uh the report?", "Can you send the report?"),
            ("I was thinking um. We should go.", "I was thinking. We should go."),
            ("I am not sure, uh. Let's go home.", "I am not sure. Let's go home."),
            ("Um. We should go.", "We should go."),
            ("Is it ready, uh?", "Is it ready?"),
            ("I, um, think so too.", "I think so too."),
            ("Uhhh, ummm, let me check it.", "Let me check it."),
            ("It is done. Um, we should ship it.", "It is done. We should ship it."),
            ("We should er go now.", "We should go now."),
            ("I need um a word with you.", "I need a word with you."),
            ("He made uh a sound decision.", "He made a sound decision."),
            ("She said um she would come.", "She said she would come."),
            ("She said um the meeting is off.", "She said the meeting is off."),
            ("Let's meet um at 3 pm.", "Let's meet at 3 pm."),
            ("He left um the keys.", "He left the keys."),
        ])

    # The comma goes with the hesitation only when the clause runs on.
    def test_a_hesitation_inside_a_clause_takes_its_commas(self):
        self.table([
            ("We have 5, um, people coming.", "We have 5 people coming."),
            ("We need two, uh, chairs.", "We need two chairs."),
            ("Check this, um, file.", "Check this file."),
            ("Every, um, day it fails.", "Every day it fails."),
            ("Each, uh, team has a lead.", "Each team has a lead."),
            ("It costs 5 dollars per, um, user.", "It costs 5 dollars per user."),
            ("It is the same, uh, problem.", "It is the same problem."),
            ("Can you, um, open it?", "Can you open it?"),
            ("I saw that, um, yesterday.", "I saw that yesterday."),
            ("It, um, works now.", "It works now."),
            ("He is not, uh, ready.", "He is not ready."),
            ("We won't, um, ship today.", "We won't ship today."),
            ("I can't, um, remember his name.", "I can't remember his name."),
            ("The build isn't, uh, green.", "The build isn't green."),
            # The object of a verb, with more of the same clause after it.
            ("I'll let you, um, know.", "I'll let you know."),
            ("I want you, um, to come.", "I want you to come."),
            ("Can you make it, um, bigger?", "Can you make it bigger?"),
            ("Turn it, uh, off.", "Turn it off."),
            ("We gave it, um, to Sarah.", "We gave it to Sarah."),
            ("I'll send you, um, the link.", "I'll send you the link."),
            ("Thank you, um, so much.", "Thank you so much."),
            ("I'd rather not, uh, go.", "I'd rather not go."),
            ("I don't, um, have time.", "I don't have time."),
            ("I can't, um, do it today.", "I can't do it today."),
            ("This isn't, um, the best idea.", "This isn't the best idea."),
            ("Give me another, um, chance.", "Give me another chance."),
            ("It is, um, what it is.", "It is what it is."),
            ("It was, um, a lot of work.", "It was a lot of work."),
            ("It was, um, the best thing we did.", "It was the best thing we did."),
            ("Can, um, everyone hear me?", "Can everyone hear me?"),
            ("Can, um, you open it?", "Can you open it?"),
            ("What, um, happened?", "What happened?"),
            ("So what, um, is the plan?", "So what is the plan?"),
            ("Put this, um, on the list.", "Put this on the list."),
            ("I'll take 5, um, for the team.", "I'll take 5 for the team."),
            ("This, um, is broken.", "This is broken."),
            ("It just, um, works.", "It just works."),
            ("Not, um, really.", "Not really."),
            ("I'm not, um, a fan.", "I'm not a fan."),
            ("He didn't, uh, tell me.", "He didn't tell me."),
            ("It is, um, to him.", "It is to him."),
            ("It is, um, two of them.", "It is two of them."),
            ("It is, um, the file that broke.", "It is the file that broke."),
            ("It is, um, my sister's red bed.", "It is my sister's red bed."),
            ("Send it, um, when you can.", "Send it when you can."),
            ("Did you do it, um, or not?", "Did you do it or not?"),
            ("We decided not, um, to go.", "We decided not to go."),
            ("I think this, um, file is broken.", "I think this file is broken."),
            ("Those, uh, reports look good.", "Those reports look good."),
            ("I'm 40, um, years old.", "I'm 40 years old."),
            ("We should, um, maybe look at it.", "We should maybe look at it."),
        ])

    # The first one leaves a marker behind. The second still sees the plain words.
    def test_two_hesitations_in_one_sentence(self):
        self.table([
            ("Um, can you, uh, open it?", "Can you open it?"),
            ("So, uh, did they, um, call you?", "So, did they call you?"),
            ("Uh, when will you, um, arrive?", "When will you arrive?"),
            ("Um, I can't, uh, find it.", "I can't find it."),
            ("So, uh, are you, um, free on Friday?", "So, are you free on Friday?"),
        ])

    def test_a_hesitation_between_two_statements_leaves_a_comma(self):
        self.table([
            ("Don't delete it, um, archive it.", "Don't delete it, archive it."),
            ("Don't touch that, uh, call Sam first.", "Don't touch that, call Sam first."),
            ("I love you, um, see you later.", "I love you, see you later."),
            ("Don't do that, um, tomorrow we have a call.", "Don't do that, tomorrow we have a call."),
            ("Certainly not, um, call the police.", "Certainly not, call the police."),
            ("Check this, um, then call me.", "Check this, then call me."),
            ("We need five, um, I think.", "We need five, I think."),
            ("I can't, um, maybe next week.", "I can't, maybe next week."),
            ("I can't, um, the shop was closed.", "I can't, the shop was closed."),
            ("I can't, um, kids are asleep.", "I can't, kids are asleep."),
            ("I can't, uh, let me check.", "I can't, let me check."),
            ("I would, um, my phone died.", "I would, my phone died."),
            ("He isn't, um, everyone left.", "He isn't, everyone left."),
            ("I don't, um, what do you think?", "I don't, what do you think?"),
            ("I'll take another, um, thanks.", "I'll take another, thanks."),
            ("I can't, um, tomorrow we leave.", "I can't, tomorrow we leave."),
            ("I can't, um, please call me.", "I can't, please call me."),
            ("I can't, um, trains stop early.", "I can't, trains stop early."),
            ("I can't, um, do you have time?", "I can't, do you have time?"),
            ("I can't, um, let me call you back.", "I can't, let me call you back."),
            ("At 5, um, a man called.", "At 5, a man called."),
            ("I don't, um, when you left I cried.", "I don't, when you left I cried."),
            ("I would, um, everyone left.", "I would, everyone left."),
            ("It is, um, Sam is here.", "It is, Sam is here."),
            ("It is, um, that broke already.", "It is, that broke already."),
            ("It is, um, the kids'll be late.", "It is, the kids'll be late."),
            ("I did it, um, it's broken.", "I did it, it's broken."),
            ("I love you, um, so I stayed.", "I love you, so I stayed."),
            ("We have 5, um, so let's go.", "We have 5, so let's go."),
            ("You can delete, um, thanks.", "You can delete, thanks."),
            ("It is, um, it's broken.", "It is, it's broken."),
            ("I would, um, thanks.", "I would, thanks."),
            ("I would, um, maybe tomorrow.", "I would, maybe tomorrow."),
            ("I hope not, um, let me check.", "I hope not, let me check."),
            ("I put it there, um, there is a bug.", "I put it there, there is a bug."),
            ("Leave it, um, there is a bug.", "Leave it, there is a bug."),
            ("Leave it, um, that's fine.", "Leave it, that's fine."),
            ("Leave it, um, thanks.", "Leave it, thanks."),
            ("I did it, um, can you check?", "I did it, can you check?"),
            ("Yeah, um, that makes sense.", "Yeah, that makes sense."),
            ("Call 555 1234, um, today.", "Call 555 1234, today."),
            ("At 5, um, two of them left.", "At 5, two of them left."),
            ("I love it, um, the colors are great.", "I love it, the colors are great."),
        ])

    def test_a_removed_hesitation_leaves_no_marks_behind(self):
        self.table([
            ("There's a, uh, an issue with the server.", "There's an issue with the server."),
            ("A, an issue came up.", "An issue came up."),
            ("I was thinking... um... maybe we should go.", "I was thinking... maybe we should go."),
            ('He said "um, hello."', 'He said "hello."'),
            ('She said, "Um, I don\'t know," and left.', 'She said, "I don\'t know," and left.'),
            ('"Um," she said, "I don\'t know."', '"Um," she said, "I don\'t know."'),
            ("So - um - yes, we can do that.", "So - yes, we can do that."),
            ("I'd say um ten people.", "I'd say ten people."),
        ])

    def test_words_that_look_like_hesitations_stay(self):
        self.same(
            "The options are surgery, ER, or ICU.",
            "The units are cm, mm, and km.",
            "Go to the hospital, ER entrance.",
            "Yes, uh-huh, that sounds right.",
            "The size is cm or mm on the drawing.",
            "The drawing uses cm, not mm.",
            "The screw is five mm wide.",
            "Uh huh, sounds good.",
            "Uh oh, the build broke.",
            "Mhm, that works for me.",
        )

    def test_removed_hesitations_are_not_unknown_words(self):
        self.assertEqual(clean("Hmm, I am not sure."), ("I am not sure.", []))
        self.assertEqual(clean("Umm I think so."), ("I think so.", []))
        self.assertEqual(clean("Mhm, that works for me."), ("Mhm, that works for me.", []))

    # "A" as a label, and "my wife and I" as the subject, are not stutters.
    def test_labels_and_subjects_are_not_stutters(self):
        self.same(
            "Candidate A, a strong engineer, wants more money.",
            "Client A, a bank, pays late.",
            "Candidate A, an engineer, wants more money.",
            "We chose option a, an easy one.",
            "I got an A, a great result.",
            "My wife and I, I'm sure, will come.",
            "The team and I, I've told you, disagree.",
        )

    # Layout (RT19, SK2).
    def test_layout_commands(self):
        self.table([
            ("Thanks for the update. New line. See you soon.", "Thanks for the update.\nSee you soon."),
            ("New paragraph. The report is ready.", "The report is ready."),
            ("The report is ready. New paragraph. New line, The budget is late.",
             "The report is ready.\n\nThe budget is late."),
        ])

    # Spoken punctuation (SC4 to SC6, M3).
    def test_spoken_marks_become_marks(self):
        self.table([
            ("Hi team comma please check it full stop it is red.", "Hi team, please check it. It is red."),
            ("What is your plan for this week question mark", "What is your plan for this week?"),
            ("Is this the right time question mark", "Is this the right time?"),
            ("Can you send me the report question mark", "Can you send me the report?"),
            ("It is done full stop 5 people came.", "It is done. 5 people came."),
            ("On Monday comma 5 people came.", "On Monday, 5 people came."),
            ('I said hello comma "thanks" and left.', 'I said hello, "thanks" and left.'),
            ("Good job everyone. Exclamation mark.", "Good job everyone!"),
            ("Good morning team comma", "Good morning team,"),
            ("Dear Anna comma thank you for your letter full stop kind regards comma Tom",
             "Dear Anna, thank you for your letter. Kind regards, Tom"),
            ("Hi Sam comma please check the report full stop.", "Hi Sam, please check the report."),
            ("Look, it is 5 full stop we should go.", "Look, it is 5. We should go."),
            ("Thanks comma Bob", "Thanks, Bob"),
            ("If you agree comma let me know soon.", "If you agree, let me know soon."),
            ("We won. Great work exclamation mark", "We won. Great work!"),
            ("We tried, all good full stop", "We tried, all good."),
        ])

    # Without a typed mark, a spoken one at the end shows that all of them are spoken.
    def test_a_dictation_that_speaks_all_its_marks(self):
        self.table([
            ("The plan is ready full stop we can start full stop", "The plan is ready. We can start."),
            ("On Monday comma we ship full stop", "On Monday, we ship."),
            ("However comma I disagree full stop", "However, I disagree."),
            ("I understand full stop", "I understand."),
            ("Ready question mark", "Ready?"),
            ("You are coming tomorrow question mark", "You are coming tomorrow?"),
            ("Is this a good idea question mark", "Is this a good idea?"),
            ("Hey Sam comma is it ready question mark", "Hey Sam, is it ready?"),
            ("Are you coming question mark let me know full stop", "Are you coming? Let me know."),
            ("The call is at 5 full stop", "The call is at 5."),
            ("What a day exclamation mark", "What a day!"),
            ("I quit exclamation mark", "I quit!"),
            ("We sent it to a friend comma then left full stop", "We sent it to a friend, then left."),
            ("We need eggs comma milk comma and bread full stop", "We need eggs, milk, and bread."),
            ("We need eggs comma milk comma and bread full stop.", "We need eggs, milk, and bread."),
        ])

    def test_a_mark_that_is_a_noun_stays_among_spoken_marks(self):
        for raw, expected in (
                ("Skip comma after the last item full stop", "Skip comma after the last item."),
                ("He came to a grinding full stop", "He came to a grinding full stop."),
                ("The date is still an annoying question mark", "The date is still an annoying question mark."),
                ("The parser needs full stop", "The parser needs full stop."),
                ("It costs 3 comma 5 euros full stop", "It costs 3 comma 5 euros."),
                ("That's great exclamation mark see you soon exclamation mark",
                 "That's great exclamation mark see you soon!"),
                # Some marks are typed, or the last one is no sentence end: not all are spoken.
                ("Well, the launch date remains question mark", "Well, the launch date remains question mark."),
                ("Look, he loves exclamation mark", "Look, he loves exclamation mark."),
                ("I am happy comma", "I am happy comma."),
                ("Is there question mark support", "Is there question mark support."),
                ("You came question mark let me know full stop", "You came question mark let me know."),
                ("Paris comma France", "Paris comma France.")):
            with self.subTest(raw=raw):
                self.assertEqual(rules(raw), (expected, ["spoken-punctuation"]))

    # Times (SC10 to SC12, M2).
    def test_times(self):
        self.table([
            ("Finish by 5 p.m. Friday please.", "Finish by 5 pm Friday please."),
            ("Call me at 3 p.m. EST.", "Call me at 3 pm EST."),
            ("At 3 p.m. I will call you.", "At 3 pm I will call you."),
            ("The call is at 3 p. M. tomorrow.", "The call is at 3 pm tomorrow."),
            ("Let's meet at one PM.", "Let's meet at 1 pm."),
            ("I work 9 AM to 5 PM.", "I work 9 am to 5 pm."),
            ("The meeting starts 9 AM and ends 5 PM.", "The meeting starts 9 am and ends 5 pm."),
            ("Tuesday 3 PM and Thursday 4 PM work.", "Tuesday 3 pm and Thursday 4 pm work."),
            ("From one pm to three pm.", "From 1 pm to 3 pm."),
            ("Closed one PM to two PM.", "Closed 1 pm to 2 pm."),
            ("See you at one PM tomorrow.", "See you at 1 pm tomorrow."),
            ("Lunch is twelve PM to one PM.", "Lunch is 12 pm to 1 pm."),
            ("It runs ten AM to noon.", "It runs 10 am to noon."),
            ("Every 3 PM session is full.", "Every 3 pm session is full."),
        ])

    def test_the_comma_stays_when_a_new_clause_follows_the_filler(self):
        for text, expected in (
                ("Hi Sam, how are you, um, did you get my email?", "Hi Sam, how are you, did you get my email?"),
                ("How are you, like, did you sleep well?", "How are you, did you sleep well?"),
                ("How are you, um, today?", "How are you today?"),
                ("What do you, um, think?", "What do you think?"),
                ("Put it, um, on the list.", "Put it on the list."),
                ("I sent it to you, um, by the way, the meeting moved.", "I sent it to you, by the way, the meeting moved."),
                ("I don't think I can, um, maybe later.", "I don't think I can, maybe later."),
                ("They are, uh, still here.", "They are still here."),
                ("One of, um, the best ones.", "One of the best ones."),
                ("Two steps: one, um, open the app, two, um, log in.", "Two steps:\n1. Open the app\n2. Log in")):
            self.assertEqual(clean(text), (expected, []))
        for text in ("I tried it, um, in Chrome it works.", "Where are you from, um, I'm from Rome.",
                     "It wasn't, um, Dana did it.", "Can you, um, Tom is waiting.", "I wouldn't, um, too risky.",
                     "What are you thinking of, um, the blue one?"):
            self.assertEqual(clean(text), (re.sub(r" um,", "", text), ["hesitation"]))

    def test_the_last_sentence_is_always_left_to_a_model(self):
        """It may be the speaker's own sentence or one in somebody's text, and only the meaning tells."""
        for text in (
                "The demo went well. The client wants a discount. Scratch the last sentence. The contract is almost ready.",
                "The newsletter looks good. Scratch the last line.", "I read your story. The ending is weak. Scratch the last line.",
                "Update the README. Delete the last sentence. Then push it.", "Thanks for your message. Erase the last sentence.",
                "Did you get my text? No, delete the last line. Did you get my call?",
                "Dinner is at seven. Scratch the last line I just dictated. We can meet tomorrow."):
            self.assertEqual(clean(text), (text, ["ambiguous-cut"]))
        for text in ("Please delete the last sentence.", "Could you remove the last line?", "Drop the last item from the cart.",
                     "I will scratch the last line off the list.",
                     "I'll take that back to the store tomorrow.", "We always forget the last thing on the shelf."):
            self.assertEqual(clean(text), (text, []))

    def test_a_command_that_needs_judgement_goes_to_a_model(self):
        for text in (
                # "The last part" may be only "with Anna".
                "I'll come at five with Anna. Scratch the last part.", "The demo went well. We won. Scratch that last bit.",
                # The reader may be asked to change the text.
                "The report looks good. Scratch the last line. We don't have the data.",
                "Update the menu for Friday. Scratch the last line. We ran out of fish.",
                # A text further back, or none at all, says nothing about this command.
                "Email Sarah the numbers. She was rude yesterday. Delete the last sentence. Call Tom.",
                "Text Mom that I landed. Delete the last sentence. Call Tom.",
                "I passed the driving test. My sister failed hers. Delete the last sentence. Let's celebrate on Friday.",
                "I booked a table for eight. The food is terrible there. Delete the last sentence. See you at seven.",
                "The demo was on Monday, scratch that last Friday.", "He is lazy. Scratch that last comment. He works hard.",
                # The word before the command ends another sentence.
                "I really don't trust you. Delete the last sentence. We can talk on Friday.",
                "The car is fixed. It cost a fortune. Delete the previous sentence. I can drive you tomorrow.",
                "The car is fixed. It cost a fortune. Scratch the last two sentences. I can drive you tomorrow.",
                "The car is fixed. It cost a fortune. Get rid of the last sentence. I can drive you tomorrow.",
                "Rent went up again. The kitchen needs paint. Erase that. The kitchen needs tiles.",
                "Rent went up again. The kitchen needs paint. I take that back. The kitchen needs tiles.",
                # A remark on the words, and not what was taken back.
                *(f"The meeting is on Monday. We need ten chairs. {remark} Scratch that. We need twelve chairs." for remark in (
                    "Totally wrong.", "All wrong.", "That doesn't make sense.", "Not what I meant.", "That's a bad idea.",
                    "That came out weird.", "Let me try that again.", "Wait a minute.", "That's too harsh.",
                    "That is not what I was trying to say.", "That's the wrong day.", "I said the wrong month.",
                    "That sounds too negative.", "I shouldn't have said that.", "I meant something else.",
                    "I'm not sure that's right.", "That's an old figure.", "Wrong street.")),
                *(f"The contract is signed. We need ten chairs. Scratch that. {remark} We need twelve chairs." for remark in (
                    "That was a mistake.", "I got that wrong.", "I messed up.", "That didn't sound right.",
                    "I meant the other room."))):
            out, flags = clean(text)
            self.assertEqual(out, text)
            self.assertIn("ambiguous-cut", flags, text)

    def test_words_that_only_look_doubled_or_misplaced(self):
        for text, flag in (
                ("If you don't don't worry.", "repeat"), ("People who don't don't get paid.", "repeat"),
                ("Now tap comma and then the space bar.", "spoken-punctuation"),
                ("Our new CSV parser handles comma and it fails on tabs.", "spoken-punctuation"),
                ("Matches digits, new line, or letters.", "layout"), ("Skip whitespace, new line, tab.", "layout"),
                ("I can't, um, just send it without me.", "hesitation"), ("I don't, um, only on Fridays.", "hesitation"),
                ("How are you, um, so sorry about yesterday.", "hesitation"),
                ("How are you, um, when you have a minute, call me.", "hesitation"),
                ("How are you, um, okay so I have news.", "hesitation"),
                ("How are you, um, good to see you.", "hesitation"), ("What is it, um, you want?", "hesitation"),
                ("Where are you, um, bring the charger.", "hesitation"), ("Who is it, um, Dana?", "hesitation"),
                ("Can you, um, we need this today.", "hesitation"), ("Is that, um, Sam said it was fine.", "hesitation")):
            self.assertIn(flag, clean(text)[1], text)
        for text, expected in (
                ("I don't don't want it.", "I don't want it."), ("Please don't don't touch that.", "Please don't touch that."),
                ("I'm I'm not sure.", "I'm not sure."), ("I'll I'll send it tomorrow.", "I'll send it tomorrow."),
                ("I went home comma and then I slept.", "I went home, and then I slept."),
                ("It rained all day comma and we stayed inside.", "It rained all day, and we stayed inside."),
                ("Why is it, um, so slow?", "Why is it so slow?"), ("How is that, um, okay?", "How is that okay?"),
                ("Where were you, um, when I called?", "Where were you when I called?"),
                ("How are you, um, feeling?", "How are you feeling?"),
                ("Yes, two, um, coffees, three teas.", "Yes, two coffees, three teas."),
                ("Can do 3 p.m. Okay, see you then.", "Can do 3 pm. Okay, see you then."),
                ("Is 3 p.m. OK if I bring Sam?", "Is 3 pm OK if I bring Sam?"), ("Is 9 a.m. OK, Tom?", "Is 9 am OK, Tom?"),
                ("Where is that, um, file you sent me?", "Where is that file you sent me?"),
                ("When are you, um, free this week?", "When are you free this week?"),
                ("Name, new line, phone number, new line, number of guests.", "Name,\nPhone number,\nNumber of guests."),
                ("Is dinner at 7 p.m. OK if I bring Sam?", "Is dinner at 7 p.m. OK if I bring Sam?"),
                ("Is lunch at 1 p.m. OK, or later?", "Is lunch at 1 p.m. OK, or later?"),
                ("Can you do 3 p.m. OK?", "Can you do 3 p.m. OK?"),
                ("Hi Sam, is 3 p.m. OK?", "Hi Sam, is 3 pm OK?"), ("Is 3 p.m. okay with you?", "Is 3 pm okay with you?")):
            self.assertEqual(clean(text), (expected, []))

    def test_doubled_contractions_and_a_spoken_comma_before_and(self):
        for text, expected in (("It's it's not working.", "It's not working."), ("I, I don't know.", "I don't know."),
                               ("I'm tired comma but I'll finish it", "I'm tired, but I'll finish it."),
                               ("Is 3 p.m. OK with you?", "Is 3 pm OK with you?")):
            self.assertEqual(clean(text), (expected, []))

    def test_a_new_line_after_an_everyday_space_or_quote_still_works(self):
        for text, expected in (
                ("Thanks for the quote, new paragraph, and we will come back to you.",
                 "Thanks for the quote,\n\nAnd we will come back to you."),
                ("I left a quote, new line, and I hope you like it.", "I left a quote,\nAnd I hope you like it."),
                ("Please close the tab, new line, and then open the settings.",
                 "Please close the tab,\nAnd then open the settings.")):
            self.assertEqual(clean(text), (expected, []))

    def test_the_dot_of_pm_ends_a_sentence_only_when_it_must(self):
        self.assertEqual(clean("Let's meet at 5 p.m.... maybe."), ("Let's meet at 5 pm... maybe.", []))
        self.table([
            ("Meet at 5 p.m. London time.", "Meet at 5 pm London time."),
            ("The call is at 9 a.m. New York time.", "The call is at 9 am New York time."),
            ("On Monday at 3 p.m. I have a call.", "On Monday at 3 pm I have a call."),
            ("Tomorrow at 9 a.m. I will call the bank.", "Tomorrow at 9 am I will call the bank."),
            ("Every day at 5 p.m. Sam calls me.", "Every day at 5 pm Sam calls me."),
            ("We have 9 a.m. Zoom calls every day.", "We have 9 a.m. Zoom calls every day."),
            ("If you land before 6 p.m. I can pick you up.", "If you land before 6 p.m. I can pick you up."),
            ("We open at 9 a.m. We close at five p.m. Thanks.", "We open at 9 am. We close at 5 pm. Thanks."),
            ("Cancel my 4 pm.", "Cancel my 4 pm."),
            ("See you at 5 pm... maybe.", "See you at 5 pm... maybe."),
        ])

    def test_am_and_pm_as_words_are_not_times(self):
        self.same(
            "I for one am happy with this design.",
            "I for one am with you.",
            "We compared three PM tools last week.",
            "We got two PM approvals for this.",
            "The four PM frameworks we teach are simple.",
            "My two PM colleagues are away.",
        )

    def test_a_pm_can_be_a_person(self):
        self.same(
            "We need one PM on this project.",
            "Each team has one PM and a designer.",
            "Can we hire one PM this quarter?",
            "We have 2 PM roles open.",
            "One PM left the company.",
        )

    def test_times_said_in_words_are_never_half_converted(self):
        self.same(
            "Let's meet at four ten pm.",
            "The flight is at six twelve pm.",
            "The flight leaves at seven oh five am.",
            "The call is at three thirty p.m. today.",
            "I work best in the a.m.",
            "Join the 3 p.m. Zoom call.",
        )

    # Self-corrections (SC2, SC3).
    def test_corrections_between_equal_kinds(self):
        self.table([
            ("Let's meet at 10:30, actually 11:30.", "Let's meet at 11:30."),
            ("Meet at 10:30, no, 11:30.", "Meet at 11:30."),
            ("Let's do three PM, actually four PM.", "Let's do 4 pm."),
            ("Is it Monday, sorry, Tuesday?", "Is it Tuesday?"),
            ("Let's meet at 3 pm. Actually, 4 pm.", "Let's meet at 4 pm."),
            ("Upgrade to version 1.2, sorry, 1.3.", "Upgrade to version 1.3."),
            ("The party starts at 8 pm. Actually, 9 pm.", "The party starts at 9 pm."),
            ("Dinner at 7 pm. Actually, 8 pm.", "Dinner at 8 pm."),
        ])

    # Fillers (RT11, SC14, M1).
    def test_asides_go(self):
        self.table([
            ("We should, you know, ship it.", "We should ship it."),
            ("I, like, forgot to send it.", "I forgot to send it."),
            ("We, like, need more time.", "We need more time."),
            ("Let's, like, go.", "Let's go."),
            ("It broke. You know, we should fix it today.", "It broke. We should fix it today."),
        ])

    def test_like_before_a_description_goes(self):
        self.table([
            ("It was, like, really slow.", "It was really slow."),
            ("It was, like, a hundred dollars.", "It was a hundred dollars."),
            ("She's, like, a doctor at the hospital.", "She's a doctor at the hospital."),
            ("He's, like, the best.", "He's the best."),
            ("It was, like, so good.", "It was so good."),
            ("It was, like, a lot of work.", "It was a lot of work."),
        ])

    # False alarms (RT13).
    def test_ordinary_words_stay_on_the_instant_path(self):
        self.same(
            "Sorry for the late reply.",
            "Sorry, can you send that again?",
            "I'm sorry about the delay.",
            "I can't wait to see you.",
            "Can you wait for me outside?",
            "We're gonna wait here.",
            "You gotta wait here.",
            "I wanna wait here.",
            "I'll wait for your reply.",
            "I'd rather meet on Tuesday.",
            "Use a list rather than a table.",
            "That's actually a good idea.",
            "I actually think we should ship.",
            "Just like last time, we need two reviewers.",
            "Tools like this save us a lot of time.",
            "We need one, no one on the team has it.",
            "Can you make that change today?",
            "Is it ready? No, it isn't.",
        )

    # Lists (SC8, SC9, SC23, M5).
    def test_lists(self):
        self.table([
            ("Things to do: one, buy milk, two, call Dr. Smith about the results.",
             "Things to do:\n1. Buy milk\n2. Call Dr. Smith about the results"),
            ("Questions: one, why is it slow? Two, who broke it?",
             "Questions:\n1. Why is it slow?\n2. Who broke it?"),
            ("Can you do two things for me? First, call Bob. Second, email Sam.",
             "Can you do two things for me?\n1. Call Bob\n2. Email Sam"),
            ("Thanks Bob! First, fix the login. Second, ship the release.",
             "Thanks Bob!\n1. Fix the login\n2. Ship the release"),
            ("Changes: one, set it to -5, two, use .5 instead.",
             "Changes:\n1. Set it to -5\n2. Use .5 instead"),
            ("First, wash the car. Second, call Ann. Is that okay?", "1. Wash the car\n2. Call Ann\n\nIs that okay?"),
            ("First, open the app. Second, click save. Please let me know.",
             "1. Open the app\n2. Click save\n\nPlease let me know."),
        ])

    def test_a_list_item_keeps_its_dates_and_titles(self):
        self.table([
            ("Things to do: one, call Sam, two, book the Jan. 5 flight.",
             "Things to do:\n1. Call Sam\n2. Book the Jan. 5 flight"),
            ("Things to do: one, book the Sept. 3 flight, two, call Sen. Smith.",
             "Things to do:\n1. Book the Sept. 3 flight\n2. Call Sen. Smith"),
        ])

    def test_a_closing_line_leaves_the_list(self):
        self.table([
            ("First, fix the login. Second, ship the release. Let me know when it is done.",
             "1. Fix the login\n2. Ship the release\n\nLet me know when it is done."),
        ])

    # Names, abbreviations and decimals (SC1, SC15 to SC18, SC22, M4).
    def test_ordinary_text_is_untouched(self):
        self.same(
            "Open setup.py and check the version.",
            "Rename app.js to main.js please.",
            "Send it to sam@open.ai today.",
            "Bring snacks, e.g. chips and fruit.",
            "Bring snacks, e.g., chips and fruit.",
            "We moved to the U.S. last year.",
            "She has a Ph.D. in physics.",
            "Use Python 3.x for this.",
            "I was thinking... maybe we can go later.",
            "So... is this right?",
            "Compare cats vs. dogs.",
            "I am 5 ft. tall and she is 6 ft. tall.",
            "Move it to the max. value.",
            "The value is .5 percent.",
            "I got .5 of it.",
            "Create a .py file.",
            ".5 percent is too high.",
            "If you want to come,",
            'He said "hi there."',
            "I will be late…",
            "The variable i is not set.",
            "Loop for i in range ten.",
            "Thanks for the help :)",
            "iPhone sales are up again.",
            "setup.py is broken again.",
            "Don’t send the team’s report.",
            # Found by running the rules over documentation.
            "Files that start with the . character are ignored.",
            "Without the ! only the new files are used.",
            "Run UPDATE ... WHERE on the table.",
            'Highlight "the the" in the text.',
            "The number literal ends with i or I.",
            "Press i to insert text.",
            "Use the new(er) style.",
            "Write the time as hh:mm, not hh.mm.",
            "Set Ss,Se,Ah,Al for the scan.",
            "Rename the folder, rather than delete it.",
            "I actually like the new design.",
            '"Um" is a filler word.',
            "Use a tool like Slack.",
            "No, no, that's fine.",
        )

    def test_cut_followed_by_a_coding_instruction(self):
        self.table([("Refactor the login page. Cut that. Refactor the settings page to use the new hook.",
                     "Refactor the settings page to use the new hook.")])

    def test_fillers_after_an_opening_word(self):
        self.table([("So, basically, we need to ship it.", "So, we need to ship it."),
                    ("What, uh, is that?", "What is that?")])

    def test_stray_space_before_punctuation(self):
        self.table([("Call the client , then call me .", "Call the client, then call me."),
                    ("Is it ready ?", "Is it ready?")])

    def test_lowercase_i_is_still_fixed(self):
        self.table([("I think i know, but i'm not sure.", "I think I know, but I'm not sure.")])


    def test_the_letter_i_stays_small(self):
        self.same("Increment i after each step.", "Return i when done.", "The letter i has a dot.",
                  "Set i before the loop.", "Check that i is positive.",
                  "Print i first.", "Return i early.", "Increment i twice.", "Index i should be zero.",
                  "Variable i should be zero.", "The letter i should have a dot.")
        self.table([("Yesterday i was tired, so i always say no.", "Yesterday I was tired, so I always say no.")])

    def test_a_cut_stops_at_a_real_sentence(self):
        self.table([(raw, "Email the client.") for raw in (
            "It is due Jan. 5 at noon. Scratch that. Email the client.",
            "It is due Sept. 12. Scratch that. Email the client.",
            "Call Sen. Smith about it. Scratch that. Email the client.",
            "Email the boss. Scratch, uh, that. Email the client.",
        )])
        self.table([("He sat. The dog barked. Scratch that. Email the client.", "He sat. Email the client.")])

    def test_no_as_a_plain_word_is_not_a_correction(self):
        self.same("There is no Sarah here.", "There are no two days alike.", "I have no 5 dollar bills.",
                  "Slack has no API for this.", "We need one, no one has it.")

    def test_digits_that_do_not_count_a_list(self):
        self.same("We fixed bugs 1 and 2 today.", "The features took 1 week and 2 days.",
                  "The steps are clear: step 1 is done and step 2 is not.",
                  "Things to do:\n1. Buy milk\n2. Call Bob")

    def test_words_doubled_for_effect_are_kept(self):
        self.same("The food was so so.", "It was so so good.", "I hope that that helps.",
                  "There, there, it is fine.", "I know that that is true.")


class OrdinaryRequests(unittest.TestCase):
    """The words of a command inside a plain request. Claude tends to delete
    these, so the rules answer them: nothing changes and nothing is flagged."""

    def test_requests_are_not_commands(self):
        for text in (
            "The staging bucket is old. Can you delete that?",
            "I sent the wrong file. Please remove that.",
            "Please remove that line from the config file.",
            "I uploaded the wrong photo. Could you please delete that for me?",
            "The draft is too long. Please cut that down.",
            "The intro drags. Cut that down to two lines.",
            "The budget is tight. We should cut that.",
            "It's fine. Forget that we had this conversation.",
            "The launch is on track. Forget that I asked about Monday.",
            "You are loved. Always remember that. Forget that you ever doubted it.",
            "We should launch in March. Forget that it was planned for May.",
        ):
            with self.subTest(text):
                self.assertEqual(rules(text), (text, []))

    def test_a_command_after_a_request_still_works(self):
        self.assertEqual(rules("Can you delete that? The page is slow. Scratch that. The page is fast now."),
                         ("Can you delete that? The page is fast now.", []))

    def test_a_polite_command_is_not_guessed(self):
        for text in ("The page is slow. Please scratch that. The page is fast.",
                     "The page is slow. Can you strike that?"):
            with self.subTest(text):
                self.assertEqual(rules(text), (text, ["ambiguous-cut"]))


class PronounAfterAClause(unittest.TestCase):
    def test_two_clauses_that_meet_on_the_same_word(self):
        for text in ("If I tell you, you will be surprised.",
                     "If you want it, it is in the folder.",
                     "When we shipped it, it broke."):
            with self.subTest(text):
                self.assertEqual(rules(text), (text, []))

    def test_a_restart_is_still_flagged(self):
        for text in ("When it, it breaks we should look.", "I think you, you should go."):
            with self.subTest(text):
                self.assertEqual(rules(text), (text, ["repeat"]))


class NothingLeft(unittest.TestCase):
    """An empty result is right only when the speaker took everything back."""

    def test_the_speaker_removed_everything(self):
        for raw in ("Um.", "Uh, um.", "The page is confusing. Cut that.", "Send the file. Scratch that."):
            with self.subTest(raw=raw):
                self.assertEqual(rules(raw), ("", []))

    def test_hmm_alone_is_the_whole_reply(self):
        for raw in ("Hmm.", "Hmm?", "Hmm, hmm."):
            with self.subTest(raw=raw):
                self.assertEqual(clean(raw), (raw, []))

    def test_other_empty_results_keep_the_words(self):
        for raw in ("New line.", ",", ""):
            with self.subTest(raw=raw):
                self.assertEqual(rules(raw), (raw, ["empty"]))

    def test_a_symbol_is_not_nothing(self):
        self.assertEqual(rules("👍")[0], "👍")


class FlaggedAndUntouched(unittest.TestCase):
    """Claude decides, and the text pasted without Claude keeps every word."""

    def test_mm_without_commas_may_be_the_unit(self):
        self.assertEqual(rules("The units are mm."), ("The units are mm.", ["hesitation"]))

    CASES = [
        # RT1, RT2, RT9, SK3: a repeat that may be meant.
        ("If they call, call me back.", "repeat"),
        ("Let me know who you are, are you new?", "repeat"),
        ("The first time I tried it, it worked.", "repeat"),
        ("So do I, I think.", "repeat"),
        ("The problems we have have been fixed.", "repeat"),
        ("Please log in in the morning.", "repeat"),
        ("We should turn it on on Monday.", "repeat"),
        ("We gave her her money back.", "repeat"),
        ("What he was was wrong.", "repeat"),
        ("I want to to go.", "repeat"),
        ("Most of of it is done.", "repeat"),
        ("The trash can can hold two bags.", "repeat"),
        ("The report is is ready.", "repeat"),
        ("Do do you have the file?", "repeat"),
        ("Can you go go check the logs?", "repeat"),
        ("Can you can you check the logs please?", "repeat"),
        ("I want to I want to go home.", "repeat"),
        ("We need to, we need to ship this today.", "repeat"),
        # RT3, MS1.
        # RT4, SK1, SK2, SK4: more would go than the speaker meant.
        ("The deadline is Friday and the budget is 20K, scratch that, 30K.", "ambiguous-cut"),
        ("The deadline is Friday and the budget is 20K, scratch that, the budget is 30K.", "ambiguous-cut"),
        ("The call is on Monday, scratch that, Tuesday.", "ambiguous-cut"),
        ("Send the report to John, copy Mary, scratch that, copy Steve.", "ambiguous-cut"),
        ("Can you book a table for four at seven, scratch that, eight?", "ambiguous-cut"),
        ("The call is on Monday. Scratch that. Tuesday.", "ambiguous-cut"),
        ("The call is on Monday. Scratch that. It's on Tuesday.", "ambiguous-cut"),
        ("The call is on Monday. Scratch that. Make it Tuesday.", "ambiguous-cut"),
        ("The budget is 20K. Scratch that. 30K.", "ambiguous-cut"),
        ("Meet John at noon. Scratch that. Sarah.", "ambiguous-cut"),
        ("Put it in the red box. Scratch that. The blue one.", "ambiguous-cut"),
        ("Hi Sam, the report is late. Scratch that. The report is on time.", "ambiguous-cut"),
        ("Ship it Monday. Tell the team. Scratch that, scratch that. Email the client.", "ambiguous-cut"),
        ("If you see a red wire, cut that.", "ambiguous-cut"),
        ("Scratch that. We need the other one.", "ambiguous-cut"),
        # RT5, RT12, RT17.
        ("The pricing page is confusing. No. Scratch that. The onboarding needs a new screen.", "ambiguous-cut"),
        ("The intro is too long. Cut that a bit.", "ambiguous-cut"),
        ("The U. S. team is ready. Scratch that. The UK team is ready.", "ambiguous-cut"),
        ("Choose plan B. Call the vendor. Scratch that. Email the client.", "ambiguous-cut"),
        # RT10, HC4, SC13: commands and corrections the rules never apply.
        ("Send the report to John. Email the client. Never mind that. Call them.", "ambiguous-cut"),
        ("The plan is solid. Never mind that the budget is small.", "ambiguous-cut"),
        ("Email the client. Scrap that. Call them.", "ambiguous-cut"),
        ("Email the client. Undo that. Call them.", "ambiguous-cut"),
        ("Email the client. Delete the last sentence. Call them.", "ambiguous-cut"),
        ("The server is back. It was my fault. Forget the last sentence. All jobs run.", "ambiguous-cut"),
        ("Scratch the last sentence of the draft. Send it.", "ambiguous-cut"),
        ("Send it to John, no, Sarah.", "self-correction"),
        ("Send it to John. No, Sarah.", "self-correction"),
        ("Send it to John, no Sarah.", "self-correction"),
        ("Send it to John, make that Sarah.", "self-correction"),
        ("Email the client, nope, call them.", "self-correction"),
        ("Send it to Sam, no, to Alex.", "self-correction"),
        ("Meet at 3 pm, no, make it 4 pm, and bring Sam.", "self-correction"),
        ("Send it to John, oops, Sarah.", "self-correction"),
        # RT13: the words that matter are still caught.
        ("Send it to John, sorry to Jane.", "self-correction"),
        ("Send it to John. Sorry, Jane.", "self-correction"),
        ("Send it to John, wait, Jane.", "self-correction"),
        ("Send it to John actually Jane.", "self-correction"),
        ("Send it to John or rather Jane.", "self-correction"),
        # RT19.
        ("Start each item on a new line.", "layout"),
        ("Can you add a new line?", "layout"),
        ("Move this to the next paragraph.", "layout"),
        ("We launched a new line, and it sold out.", "layout"),
        ("We launched a brand new line. It sells well.", "layout"),
        ("New line items are missing from the invoice.", "layout"),
        # SC2, SC3.
        ("Let's meet at 10:30, actually 11.", "self-correction"),
        ("Let's meet at 9:15, sorry, 10.", "self-correction"),
        ("Upgrade to version 1.2.3, actually 1.2.4.", "self-correction"),
        ("We need one hundred, sorry, fifty.", "self-correction"),
        ("It costs three fifty, sorry, four.", "self-correction"),
        ("My number is 555 1234, sorry, 1235.", "self-correction"),
        ("I can't do Monday, sorry. Tuesday?", "self-correction"),
        ("I'm not free Friday, sorry. Monday?", "self-correction"),
        ("The meeting is not on Monday, actually Tuesday.", "self-correction"),
        ("The meeting isn’t on Monday, actually Tuesday.", "self-correction"),
        ("It's not Monday, sorry, it's Tuesday.", "self-correction"),
        ("I'm busy today, sorry, tomorrow.", "self-correction"),
        ("We have none today. Sorry. Tomorrow.", "self-correction"),
        # SC4 to SC6.
        ("There is a missing comma on line 5.", "spoken-punctuation"),
        ("Add the missing semicolon.", "spoken-punctuation"),
        ("The parser fails on a trailing comma.", "spoken-punctuation"),
        ("Use the Oxford comma in the report.", "spoken-punctuation"),
        ("Export it as comma-delimited text.", "spoken-punctuation"),
        ("Export it as semicolon separated text.", "spoken-punctuation"),
        ("Press command comma to open settings.", "spoken-punctuation"),
        ("The first semicolon is wrong.", "spoken-punctuation"),
        ("The car came to a complete full stop before the light.", "spoken-punctuation"),
        ("Split the text on comma and trim it.", "spoken-punctuation"),
        ("Here is the final draft comma let me know.", "spoken-punctuation"),
        ("The budget is still a big question mark.", "spoken-punctuation"),
        ("The launch date is a huge question mark.", "spoken-punctuation"),
        ("Remove the extra exclamation point.", "spoken-punctuation"),
        ("Thanks for that comma I will call you.", "spoken-punctuation"),
        ("See you next week period I will bring the notes.", "spoken-punctuation"),
        # SC7, SC8, SC9, M6, M7, HC4.
        ("First, let me check. Give me a second, please.", "list"),
        ("First, hold on a second, I need to think.", "list"),
        ("On the agenda I only see one, but there should be two, right?", "list"),
        ("Of the bugs, we fixed one, but the other two, sadly, are open.", "list"),
        ("For the first, use red. For the second, use blue.", "list"),
        ("At first, we lost. Second, we won.", "list"),
        ("We had two issues. The first, a leak, was fixed. The second, a crack, was not.", "list"),
        ("Options: one, plan A, two, plan B. Let me know what you think.", "list"),
        ("First, I fixed the login. It was hard. Second, I shipped the release. It took two hours.", "list"),
        ("Things to do: 1, buy milk, 2, call Bob, 3, email Sam.", "list"),
        ("Things to buy, 1 milk, 2 eggs, 3 bread.", "list"),
        ("There are three goals. First point speed. Next point cost. Next point quality.", "list"),
        # RT11, SC14, M1.
        ("They like never reply.", "discourse-filler"),
        ("You like need to restart it.", "discourse-filler"),
        ("The app is like super slow.", "discourse-filler"),
        ("It's just like broken.", "discourse-filler"),
        ("I, like many others, think this is fine.", "discourse-filler"),
        ("They have three kids, you know, Sam, Alex and Kim.", "discourse-filler"),
        ("We bought apples, basically, oranges and pears.", "discourse-filler"),
        ("I like apples, you know, oranges are fine too.", "discourse-filler"),
        ("We have two choices, basically, stay or go.", "discourse-filler"),
        ("That went well, you know?", "discourse-filler"),
        ("It's a good idea, you know?", "discourse-filler"),
        ("Split it on a space or optional comma.", "spoken-punctuation"),
        ("Allow nothing other than semicolon or digits.", "spoken-punctuation"),
        ("Add optional comma support to the parser.", "spoken-punctuation"),
        ("There is a red exclamation mark.", "spoken-punctuation"),
        ("The items are separated by a tab or a comma.", "spoken-punctuation"),
        ("It was actually like slow.", "discourse-filler"),
        ("Remove um and uh from the text.", "hesitation"),
        ("The word um is a filler.", "hesitation"),
        ("Book a table for two, no three people.", "self-correction"),
        ("Send it to John. No, no, Sarah.", "self-correction"),
        ("The contact is on the page. Scratch that. Email address.", "ambiguous-cut"),
        # A filler where the comma decides the meaning.
        ("If you can, you know, call me.", "discourse-filler"),
        # Contradicting what someone else said is not a correction.
        ("The website says 5 pm. Actually, it's 6 pm.", "self-correction"),
        ("The invoice says $500. Actually, it's $450.", "self-correction"),
        ("I thought the deadline was Monday. Actually, it's Tuesday.", "self-correction"),
        ("They charged $30. Wait, it's $35.", "self-correction"),
        ("He asked if we open at 9 am. No, 10 am.", "self-correction"),
        ("The sign read 5 pm. Actually, 6 pm.", "self-correction"),
        ("The email mentions Friday. No, Thursday.", "self-correction"),
        ("The poster gives 5 pm. Wait, 6 pm.", "self-correction"),
        ("Meet at 3 pm. Actually, change it to 4 pm.", "self-correction"),
        # A correction with a bare "no".
        ("Let's meet at 3 no 4.", "self-correction"),
        ("It costs $20 no $25.", "self-correction"),
        ("Meet at four. No five.", "self-correction"),
        ("Use the blue one, no the red one.", "self-correction"),
        ("Send it to John no Sarah.", "self-correction"),
        ("Let's meet at 3... no, 4.", "self-correction"),
        ("Let's meet at 3... No, 4.", "self-correction"),
        ("Send it to John - no, Sarah.", "self-correction"),
        # A new line as one of the characters.
        ("The separator is a comma, new line, or tab.", "layout"),
        ("Remove spaces, new line, and tabs.", "layout"),
        ("Split on tab, new line, space, or comma.", "layout"),
        ("The separators are space, tab, new line.", "layout"),
        ("Split on tab, new line, etc.", "layout"),
        ("Allowed characters are letters, digits, new line, and spaces.", "layout"),
        ("New line, tab, and space are all whitespace.", "layout"),
        ("The price is $50... no, $60.", "self-correction"),
        ("Let's meet at 3 -- no, at 4.", "self-correction"),
        # The sentence before the aside is meant, and the rules can't tell.
        ("The release is on Monday. That's not right, scratch that. We release on Wednesday.", "ambiguous-cut"),
        ("The launch is in March. That's wrong. Scratch that. We ship in April.", "ambiguous-cut"),
        ("Invite Peter to the party. I changed my mind, scratch that. Ask Julia to come.", "ambiguous-cut"),
        ("The launch is in March. That's not what I meant. Scratch that. We launch in May.", "ambiguous-cut"),
        ("The launch is in March. I messed up, scratch that. We launch in May.", "ambiguous-cut"),
        ("Allow letters, new line, digits, and spaces.", "layout"),
        # "So cut that", "but forget that": said to the reader.
        ("The travel budget is too high, so cut that. We need to save money.", "ambiguous-cut"),
        ("He was rude to me, but forget that. We won the deal.", "ambiguous-cut"),
        ("The ending drags, and cut that. The intro is good.", "ambiguous-cut"),
        ("I made a typo in the title, so scratch that.", "ambiguous-cut"),
        ("The email is too long. Cut that, please.", "ambiguous-cut"),
        ("The intro drags on. Cut that please. The rest is good.", "ambiguous-cut"),
        ("Please look at slide three. Cut that, and add the new chart.", "ambiguous-cut"),
        ("The office rent is too high. Scratch that, then we can hire two people.", "ambiguous-cut"),
        # A short day or month may end the sentence.
        ("We are off Mon. The team is ready. Scratch that. Email the client.", "ambiguous-cut"),
        ("The trial starts in Jan. The team is ready. Scratch that. Email the client.", "ambiguous-cut"),
        # A mark without an article is still a noun.
        ("There should be comma after the name.", "spoken-punctuation"),
        ("You forgot semicolon.", "spoken-punctuation"),
        ("The title should have question mark.", "spoken-punctuation"),
        ("JavaScript does not require semicolon after a brace.", "spoken-punctuation"),
        ("Skip comma after the last item.", "spoken-punctuation"),
        ("Prefer comma over semicolon.", "spoken-punctuation"),
        ("Fix comma errors in the text.", "spoken-punctuation"),
        ("Check comma placement in this file.", "spoken-punctuation"),
        ("That is still one open question mark.", "spoken-punctuation"),
        ("This is the biggest question mark.", "spoken-punctuation"),
        ("The title lacks exclamation mark.", "spoken-punctuation"),
        ("Our style guide bans exclamation point.", "spoken-punctuation"),
        ("The regex eats full stop.", "spoken-punctuation"),
        ("Why is there question mark?", "spoken-punctuation"),
        ("Is he still a doubtful question mark?", "spoken-punctuation"),
        ("The project came to a grinding full stop.", "spoken-punctuation"),
        ("The bus came to a sudden full stop we got off.", "spoken-punctuation"),
        ("The text lacks full stop after the title.", "spoken-punctuation"),
        ("The tool strips full stop. We should fix that.", "spoken-punctuation"),
        ("The tool turned full stop into a dot.", "spoken-punctuation"),
        ("The app reads comma and pauses.", "spoken-punctuation"),
        ("In French comma can be a decimal sign.", "spoken-punctuation"),
        ("We do not allow comma in names.", "spoken-punctuation"),
        ("Replace comma with full stop.", "spoken-punctuation"),
        ("It can not handle comma I think.", "spoken-punctuation"),
        ("It doesn't handle comma I think.", "spoken-punctuation"),
        ("You handle comma I think.", "spoken-punctuation"),
        ("Siri hears comma and pauses.", "spoken-punctuation"),
        ("Fix the list. Comma Sam added is wrong.", "spoken-punctuation"),
        ("Full stop we are done.", "spoken-punctuation"),
        ("What does it do, the blue question mark.", "spoken-punctuation"),
        # "Like" that opens a quote, or is the verb.
        ("She was, like, what are you doing?", "discourse-filler"),
        ("And he's, like, I don't care.", "discourse-filler"),
        ("I was, like, no way.", "discourse-filler"),
        ("We were, like, let's go.", "discourse-filler"),
        ("Would you, like, some tea?", "discourse-filler"),
        ("They were, like, sure.", "discourse-filler"),
        ("He was, like, my phone died.", "discourse-filler"),
        ("He's, like, the boss fired me.", "discourse-filler"),
        ("She was, like, a guy just hit me.", "discourse-filler"),
        ("I was, like, so he quit.", "discourse-filler"),
        ("She was, like, really no thanks.", "discourse-filler"),
        ("He was, like, one second.", "discourse-filler"),
        ("He was, like, 10 people showed up.", "discourse-filler"),
        ("He was, like, the server is down.", "discourse-filler"),
        ("I'd, like, a coffee.", "discourse-filler"),
        ("I was, like, so people left.", "discourse-filler"),
        ("I was, like, so thanks.", "discourse-filler"),
        ("He was, like, my dad he left.", "discourse-filler"),
        ("We, like, to swim.", "discourse-filler"),
        ("We like started late.", "discourse-filler"),
        ("You like walked away.", "discourse-filler"),
        ("He like sat there.", "discourse-filler"),
        ("They like cannot do it.", "discourse-filler"),
        # A doubled word that is more likely a stutter.
        ("So so what do we do?", "repeat"),
        ("That that is wrong.", "repeat"),
        ("There there is a bug.", "repeat"),
        ("Now now we wait.", "repeat"),
        ("I think there there are two bugs.", "repeat"),
        ("Send the a report to Sam.", "repeat"),
        ("My wife and I I think are coming.", "repeat"),
        # The sound itself is the subject.
        ("You say um a lot in this recording.", "hesitation"),
        ("Why does the tool keep um in the text?", "hesitation"),
        ("The transcript still contains um and uh.", "hesitation"),
        ("Is um a word?", "hesitation"),
        ("There is um in the title.", "hesitation"),
        ("He uses um as a pause.", "hesitation"),
        ("Did the model leave um in the text?", "hesitation"),
        ("It deletes the um at the start.", "hesitation"),
        ("The um is annoying.", "hesitation"),
        ("Replace um with nothing.", "hesitation"),
        ("He says um the whole time.", "hesitation"),
        ("Doctors make you say ah.", "hesitation"),
        # Sentences about the items, not a list.
        ("We had two issues. One, a leak, was fixed. Two, a crack, was not.", "list"),
        ("First, the server, crashed twice. Second, the disk, filled up.", "list"),
        ("First, I fixed the login. Second, I shipped the release. It took two hours.", "list"),
        ("First, I called Sam. Second, I emailed Bob. He was angry.", "list"),
        # The last item may go on.
        ("First, install the app. Second, open the settings. When it asks, click yes.", "list"),
        ("First, fix the bug. Second, call Bob. Please ask him about the invoice.", "list"),
        ("First, fix the bug. Second, call Bob. What he says matters.", "list"),
        ("First, wash the car. Second, dry it. Do not use soap.", "list"),
        # Counted in digits without marks.
        ("Steps: 1 open it 2 close it.", "list"),
        ("Things to do: 1. buy milk 2. call Bob 3. email Sam.", "list"),
        ("My priorities are 1 speed 2 cost 3 quality.", "list"),
    ]

    def test_cases(self):
        for raw, flag in self.CASES:
            with self.subTest(raw=raw):
                out, flags = rules(raw)
                self.assertIn(flag, flags)
                self.assertEqual(out, raw)

    def test_a_filler_whose_comma_decides_the_meaning(self):
        # "If you can call me" is not what was said.
        self.assertEqual(rules("If you can, um, call me."), ("If you can, call me.", ["hesitation"]))
        for raw, expected in (
                ("I did not say that, um, Anna did.", "I did not say that, Anna did."),
                ("We decided that, um, it's fine.", "We decided that, it's fine."),
                ("I'll help you, um, write it.", "I'll help you, write it."),
                ("Leave it, um, Sam will do it.", "Leave it, Sam will do it."),
                ("Check this, um, file is missing.", "Check this, file is missing."),
                ("By 6, um, trains stop running.", "By 6, trains stop running."),
                ("At nine, um, kids go to bed.", "At nine, kids go to bed."),
                ("In room 12, um, lights are off.", "In room 12, lights are off."),
                ("We need two, um, more chairs.", "We need two, more chairs."),
                ("I hope you, um, enjoy it.", "I hope you, enjoy it."),
                ("Send it to, um, Sarah.", "Send it to, Sarah."),
                ("I can't, um, Sam left.", "I can't, Sam left."),
                ("It isn't, um, after lunch we go.", "It isn't, after lunch we go."),
                ("He isn't, um, what do you think?", "He isn't, what do you think?"),
                ("Leave it, um, after lunch we go.", "Leave it, after lunch we go."),
                ("I did it, um, is it fine?", "I did it, is it fine?"),
                ("I told you, um, thanks.", "I told you, thanks."),
                ("I miss you, um, a lot.", "I miss you, a lot."),
                ("Take that, um, book.", "Take that, book."),
                ("It's probably not, um, the best idea.", "It's probably not, the best idea."),
                ("Item 3, um, is done.", "Item 3, is done."),
                ("Fix this, uh, please.", "Fix this, please."),
                ("Read these, uh, two pages.", "Read these, two pages."),
                ("I want this, um, files are missing.", "I want this, files are missing."),
                ("Version 5, um, crashes.", "Version 5, crashes."),
                ("I paid 20, um, cash.", "I paid 20, cash."),
                ("Let me see what, um, happens.", "Let me see what, happens."),
                ("Only 4, um, people came.", "Only 4, people came."),
                ("I'll take another, um, kids love them.", "I'll take another, kids love them."),
                ("Fix this, um, Sam left.", "Fix this, Sam left."),
                ("He said certainly not, um, call the police.", "He said certainly not, call the police."),
                ("I did it, um, two of them.", "I did it, two of them."),
                ("Take that, um, picture I took.", "Take that, picture I took."),
                ("We decided that, um, test the app first.", "We decided that, test the app first."),
                ("Did you send it, um, when I asked?", "Did you send it, when I asked?"),
                ("Buy it, um, a great deal.", "Buy it, a great deal.")):
            with self.subTest(raw=raw):
                self.assertEqual(rules(raw), (expected, ["hesitation"]))

    def test_fixes_still_apply_to_a_flagged_dictation(self):
        # The greeting and its paragraph break survive a cut the rules can't place.
        self.assertEqual(rules("Hi Sam, new paragraph, the report is late, scratch that, the report is on time."),
                         ("Hi Sam,\n\nThe report is late, scratch that, the report is on time.", ["ambiguous-cut"]))
        self.assertEqual(rules("Um, send the the file to John, no, Sarah."),
                         ("Send the file to John, no, Sarah.", ["self-correction"]))


class Words(unittest.TestCase):
    """The word lists, in a copy of the source folder."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        shutil.copy(os.path.join(SRC, "cleanup_rules.py"), self.dir)

    def path(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, data):
        with open(self.path(name), "wb") as f:
            f.write(data)

    def run_python(self, code):
        p = subprocess.run(["/usr/bin/python3", "-c", code], cwd=self.dir, timeout=60,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        return p.stdout.decode().split()

    def test_both_files_with_comments_and_phrases(self):
        self.write("base-words.txt", b"# section\nzorbase # note\n")
        self.write("known-words.txt", b"\xef\xbb\xbfZorfirst\nWizpr Flowzor, Quexly # friendzor\n")
        self.assertEqual(self.run_python(
            "import cleanup_rules as c\n"
            "for w in 'zorbase zorfirst Wizpr flowzor quexly friendzor'.split(): print(c.is_known(w))"),
            ["True"] * 5 + ["False"])

    def test_bad_or_missing_files_do_not_raise(self):
        code = "import cleanup_rules as c; print(c.is_known('zorgood'), c.is_known('house'))"
        self.assertEqual(self.run_python(code), ["False", "True"])
        self.write("known-words.txt", b"Jos\xe9\nzorgood\n")
        self.assertEqual(self.run_python(code), ["True", "True"])
        self.write("known-words.txt", "zorgood".encode("utf-16"))
        self.assertEqual(self.run_python(code), ["False", "True"])

    def test_refresh_words(self):
        self.assertEqual(self.run_python(
            "import os, cleanup_rules as c\n"
            "print(c.refresh_words())\n"
            "open('known-words.txt', 'w').write('zornew')\n"
            "print(c.is_known('zornew'), c.refresh_words(), c.is_known('zornew'), c.refresh_words())\n"
            "open('known-words.txt', 'w').write('zorold')\n"
            "os.utime('known-words.txt', (1, 1))\n"
            "print(c.refresh_words(), c.is_known('zornew'), c.is_known('zorold'), c.is_known('house'))\n"
            "os.remove('known-words.txt')\n"
            "print(c.refresh_words(), c.is_known('zorold'))"),
            "False False True True False True False True True True False".split())

    def test_suffixes(self):
        for word in ("larger", "largest", "safer", "nicest", "bigger", "biggest"):
            self.assertTrue(cleanup_rules.is_known(word), word)
        self.assertFalse(cleanup_rules.is_known("Chulino"))

    def test_command_line(self):
        p = subprocess.run(["/usr/bin/python3", "cleanup_rules.py"], cwd=self.dir, timeout=60,
                           input="Um, it’s the the café.".encode(), stdout=subprocess.PIPE)
        self.assertEqual(p.returncode, 0)
        reply = json.loads(p.stdout.decode("ascii"))
        self.assertEqual(sorted(reply), ["flags", "text"])
        self.assertEqual(reply["text"], "It’s the café.")


class RealisticDictations(unittest.TestCase):
    def test_spoken_bullet_points(self):
        self.assertEqual(rules("Things to buy. Bullet point, milk. Bullet point, eggs. Bullet point, bread."),
                         ("Things to buy:\n- Milk\n- Eggs\n- Bread", []))
        self.assertIn("list", rules("Shopping. Bullet point, milk. Bullet point, eggs. Call me later.")[1])
        for text in ("Add a bullet point, then a table.", "Bullet point one is wrong. Bullet point two is fine."):
            self.assertEqual(rules(text)[0], text)
        self.assertEqual(rules("We launch in March. Scratch that, we launch in May. Tell the team."), ("We launch in May. Tell the team.", []))

    def test_a_filler_that_ended_the_sentence_too_early(self):
        self.assertEqual(rules("Can you add a, um. A loading spinner to the page?")[0], "Can you add a loading spinner to the page?")
        for text, kept in (("I told her, um. Her brother is coming on Sunday.", "I told her. Her brother is coming on Sunday."),
                           ("That's the house we looked at, um. At noon we left for Berlin.", "That's the house we looked at. At noon we left for Berlin.")):
            self.assertEqual(rules(text)[0], kept)

    def test_a_remark_about_the_text_is_never_left_without_its_command(self):
        for text in ("The meeting went well. The client was rude. Cut that, I don't want that in the notes.",
                     "We should fire the agency. I don't want that in writing. Scratch that. We should talk to the agency.",
                     "The rent is 900. The number is from last year. Scratch that. We pay 950 now.",
                     "I can come on Friday. I have the dentist that morning. Scratch that. I can come on Monday."):
            self.assertIn("ambiguous-cut", rules(text)[1], text)


class Markers(unittest.TestCase):
    def test_private_markers_in_the_input_are_dropped(self):
        for code in range(0xE000, 0xE004):
            self.assertEqual(rules(f"The build{chr(code)} is green.")[0], "The build is green.")


if __name__ == "__main__":
    unittest.main()
