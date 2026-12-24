"""The Open Mic service, run for real against stand-in claude and hex commands.

Every test talks HTTP to a real service process in a temporary home folder, on
a free port. The stand-ins for claude and codex are told to fail through
fake-claude.json and fake-codex.json, see tests/fakes. Only a few classes at the
end load the service as a module: they need two things to happen in an exact
order, or a clock that they can move.

Run from the repository root: python3 -m unittest discover -s tests
"""
import concurrent.futures
import http.client
import importlib.util
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
FAKES = os.path.join(ROOT, "tests", "fakes")
with open(os.path.join(ROOT, "src", "cleanup_rules.py")) as f:
    THE_RULES = f.read()
TOKEN = "t0k3n"
FLAGGED = "It was like really slow."
RULED = "Um, can you check the the logs please?"

# Starts the service with other values for its constants, such as shorter waits.
LAUNCH = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("service", sys.argv[1])
service = importlib.util.module_from_spec(spec)
spec.loader.exec_module(service)
for name, value in json.loads(sys.argv[2]).items():
    assert hasattr(service, name), name
    setattr(service, name, value)
service.main()
"""

# The stand-ins may take long on a busy Mac. Tests about the time limit set their own.
PATIENT = {"MAX_WAIT_S": 12, "LONGEST_WAIT_S": 12}

RECORDER = """#!/bin/bash
printf '%s\\n' "${@: -1}" >> "$(dirname "$0")/notices"
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(check, seconds=30):
    """Wait until check() gives a true value. The limit is long because a busy Mac is slow."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"still not true after {seconds} s")


class Service:
    """A running service with its own home folder, token, port and stand-ins."""

    def __init__(self, plan=None, constants=None, env=None, files=None, wait=True):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="open mic "))
        self.dir = os.path.join(self.home, "hex")
        shutil.copytree(os.path.join(ROOT, "src"), self.dir, ignore=shutil.ignore_patterns("__pycache__"))
        for name, text in dict({"cleanup-token": TOKEN + "\n"}, **(files or {})).items():
            self.write(name, text)
        self.plan(**(plan or {}))
        self.notifier = os.path.join(self.home, "notifier")
        with open(self.notifier, "w") as f:
            f.write(RECORDER)
        os.chmod(self.notifier, 0o755)
        self.hex_state = os.path.join(self.home, "hex-state.json")
        with open(self.hex_state, "w") as f:
            f.write("{}")
        self.port = free_port()
        self.env = dict(HOME=self.home, USER="tester", PATH="/usr/bin:/bin:/usr/sbin:/sbin",
                        OPEN_MIC_DIR=self.dir, OPEN_MIC_PORT=str(self.port),
                        OPEN_MIC_CLAUDE=os.path.join(FAKES, "claude"), OPEN_MIC_CODEX="off",
                        OPEN_MIC_HEX=os.path.join(FAKES, "hex"), FAKE_HEX_STATE=self.hex_state,
                        OPEN_MIC_NOTIFIER=self.notifier, PYTHONDONTWRITEBYTECODE="1")
        self.env.update(env or {})
        self.constants = dict(PATIENT, **(constants or {}))
        self.start(wait)

    def start(self, wait):
        program = os.path.join(self.dir, "open-mic-server.py")
        command = ["/usr/bin/python3", "-c", LAUNCH, program, json.dumps(self.constants)]
        with open(self.log_file(), "w") as log:
            self.proc = subprocess.Popen(command, env=self.env, stderr=log)
        if wait:
            wait_for(self.answers)

    def answers(self):
        if self.proc.poll() is not None:
            raise AssertionError("the service ended:\n" + self.log())
        try:
            socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
            return True
        except OSError:
            return False

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        for pid in filter(alive, self.started() + self.started("codex")):  # a hanging stand-in must not outlive its test
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        shutil.rmtree(self.home, ignore_errors=True)

    def write(self, name, text):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text)

    def log_file(self):
        return os.path.join(self.home, "service.log")

    def log(self):
        with open(self.log_file(), errors="replace") as f:
            return f.read()

    def plan(self, model="claude", **plan):
        """Tell the stand-in how to behave from now on."""
        path = os.path.join(self.home, f"fake-{model}.json")
        with open(path + ".tmp", "w") as f:
            json.dump(plan, f)
        os.replace(path + ".tmp", path)

    def model_log(self, model="claude"):
        try:
            with open(os.path.join(self.home, f"fake-{model}.log")) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def seen(self, model="claude"):
        """What the stand-in was given: its arguments (claude only) and the messages, in order."""
        with open(os.path.join(self.home, f"fake-{model}.seen")) as f:
            return [json.loads(line) for line in f]

    def started(self, model="claude"):
        return [int(line.split()[1]) for line in self.model_log(model) if line.startswith("start ")]

    def asked(self, model="claude"):
        return [int(line.split()[1]) for line in self.model_log(model) if line.startswith("ask ")]

    def notices(self):
        try:
            with open(os.path.join(self.home, "notices")) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def wait_until_warm(self, count=2, model="claude"):
        """Wait until `count` started stand-ins are alive."""
        wait_for(lambda: sum(alive(p) for p in self.started(model)) >= count)

    def wait_until_ready(self, *models):
        """Wait until every started stand-in has told the service that it is ready."""
        wait_for(lambda: all(f"{m} is ready" in self.log() for m in models or ["claude"]))

    def post(self, body, token=TOKEN, path="/clean", headers=None):
        """Send one dictation. Gives (status, x-open-mic-source, body)."""
        sent = {"authorization": f"Bearer {token}"}
        sent.update(headers or {})
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            connection.request("POST", path, body.encode() if isinstance(body, str) else body, sent)
            reply = connection.getresponse()
            return reply.status, reply.getheader("x-open-mic-source"), reply.read().decode()
        finally:
            connection.close()

    def raw(self, data, close_writing=False):
        """Send bytes as they are and give the first line of the answer."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:
            s.sendall(data)
            if close_writing:
                s.shutdown(socket.SHUT_WR)
            return s.makefile("rb").readline().decode().strip()


def alive(pid):
    """True for a running stand-in claude. macOS reuses process ids, so the command is checked too."""
    found = subprocess.run(["/bin/ps", "-o", "stat=", "-o", "command=", "-p", str(pid)],
                           capture_output=True, text=True).stdout
    return not found.startswith("Z") and (FAKES in found or "/open mic " in found)


# The time limit of a test in which the stand-in never answers.
HASTY = {"MAX_WAIT_S": 0.6, "LONGEST_WAIT_S": 0.6}


class ServiceTest(unittest.TestCase):
    def service(self, *args, **kwargs):
        service = Service(*args, **kwargs)
        self.addCleanup(service.stop)
        return service

    def codex_service(self, codex=None, env=None, **kwargs):
        """A service with both models, once they are ready."""
        s = self.service(env=dict(env or {}, OPEN_MIC_CODEX=os.path.join(FAKES, "codex")), wait=False, **kwargs)
        s.plan("codex", **(codex or {}))
        wait_for(s.answers)
        plan = kwargs.get("plan") or {}
        ready = [] if plan.keys() & {"start-delay", "ready"} or plan.get("answer") == "deaf" else ["claude"]
        s.wait_until_ready(*ready + ([] if "start" in (codex or {}) else ["codex"]))
        return s

    def partial(self, service, text=FLAGGED, **kwargs):
        """The service must answer with the rules' text, marked as partial."""
        self.assertEqual(service.post(text, **kwargs), (200, "partial", f"<final>{text}</final>"))


class Answers(ServiceTest):
    """A healthy service, shared by tests that do not change it."""

    @classmethod
    def setUpClass(cls):
        cls.shared = Service()

    @classmethod
    def tearDownClass(cls):
        cls.shared.stop()

    def test_rules_answer_without_claude(self):
        before = len(self.shared.asked())
        self.assertEqual(self.shared.post(RULED), (200, "rules", "<final>Can you check the logs please?</final>"))
        self.assertEqual(len(self.shared.asked()), before)

    def test_the_installers_check_is_answered_by_the_rules(self):
        self.assertEqual(self.shared.post("Open Mic is ready."), (200, "rules", "<final>Open Mic is ready.</final>"))

    def test_flagged_text_goes_to_claude(self):
        self.assertEqual(self.shared.post(FLAGGED), (200, "claude", f"<final>CLAUDE: {FLAGGED}</final>"))

    def test_every_claude_request_gets_its_own_answer_from_a_new_worker(self):
        for i in range(4):
            text = f"Item {i} was like slow."
            self.assertEqual(self.shared.post(text), (200, "claude", f"<final>CLAUDE: {text}</final>"))
        self.assertEqual(len(set(self.shared.asked())), len(self.shared.asked()))

    def test_hex_vocabulary_words_stay_on_the_rules_path(self):
        # "Zorblax" is unknown to the dictionary but in the stand-in Hex vocabulary.
        text = "Ask Zorblax about the release."
        wait_for(lambda: self.shared.post(text) == (200, "rules", f"<final>{text}</final>"))

    def test_a_cancelled_dictation_pastes_nothing(self):
        for text in ("Um.", "The page is confusing. Cut that."):
            self.assertEqual(self.shared.post(text), (200, "rules", "<final></final>"), text)

    def test_wrong_token_or_path_is_refused(self):
        for token in ("wrong", "", TOKEN + "x", "tökén"):
            headers = {"authorization": f"Bearer {token}".encode("utf-8")}
            self.assertEqual(self.shared.post("Hello there.", headers=headers)[0], 403, token)
        self.assertEqual(self.shared.post("Hello there.", path="/other")[0], 403)
        self.assertEqual(self.shared.post("a" * 300000, token="wrong")[0], 403)

    def test_a_malformed_request_gets_a_clear_status_at_once(self):
        head = f"POST /clean HTTP/1.1\r\nhost: x\r\nauthorization: Bearer {TOKEN}\r\n"
        for lengths, body in (("content-length: abc\r\n", b"Hello."), ("content-length: -1\r\n", b"Hello."),
                              ("content-length: \xb2\r\n", b"Hello."), ("", b""), ("content-length: 0\r\n", b""),
                              ("content-length: 2\r\n", b"\xff\xfe"), ("content-length: 2\r\n", b"  ")):
            data = (head + lengths + "\r\n").encode("latin-1") + body
            self.assertIn(" 400 ", self.shared.raw(data), lengths)
        self.assertIn(" 400 ", self.shared.raw((head + "content-length: 50\r\n\r\nHello.").encode(), close_writing=True))
        self.assertNotIn("Traceback", self.shared.log())

    def test_a_body_that_never_arrives_is_given_up(self):
        started = time.time()
        reply = self.shared.raw(f"POST /clean HTTP/1.1\r\nauthorization: Bearer {TOKEN}\r\ncontent-length: 50\r\n\r\nHi".encode())
        self.assertIn(" 400 ", reply)
        self.assertLess(time.time() - started, 25)

    def test_a_silent_connection_is_closed(self):
        with socket.create_connection(("127.0.0.1", self.shared.port), timeout=30) as s:
            self.assertEqual(s.recv(1), b"")

    def test_too_much_text_is_refused(self):
        self.assertEqual(self.shared.post("a" * 200001)[0], 413)
        self.assertEqual(self.shared.post("a " * 2000000)[0], 413)


class Approval(ServiceTest):
    """Hex pastes the words uncleaned until the person allows a new or changed config."""

    def hex_says(self, service, hash="b2", approved="a1", id="open-mic", permissions=True, state="active", chosen="open-mic"):
        folder = os.path.join(service.home, "Library", "Application Support", "hex")
        os.makedirs(folder, exist_ok=True)
        status = {"transformations": [{"id": id}], "permissions": {"hash": hash, "fetch": True} if permissions else None,
                  "hostState": state}
        settings = {"dictation_processing": {"default_mode": {"transformations": [chosen]}, "modes": []}}
        # "starting" first: the service may look at any moment, and files that do not belong together tell it nothing.
        for name, content in (("personal-commands.json", dict(status, hostState="starting")), ("settings.json", settings),
                              ("transform-trust.json", {"approved": approved}), ("personal-commands.json", status)):
            self.hex_file(service, name, content)
        return folder

    def hex_file(self, service, name, content):
        path = os.path.join(service.home, "Library", "Application Support", "hex", name)
        with open(path + ".new", "w") as f:
            json.dump(content, f)
        os.replace(path + ".new", path)

    def test_a_waiting_config_is_told_and_told_again(self):
        s = self.service(constants={"HEX_RUNS": ["/usr/bin/true"], "APPROVAL_CHECK_S": 0.05, "APPROVAL_AGAIN_S": 1})
        self.hex_says(s)
        wait_for(lambda: len(s.notices()) >= 2)
        self.assertIn("Output", s.notices()[0])
        self.assertIn("waits for approval", s.log())
        self.hex_says(s, approved="b2")
        wait_for(lambda: "Hex config is approved" in s.log())
        count = len(s.notices())
        time.sleep(1.5)
        self.assertEqual(len(s.notices()), count)

    def test_a_restart_of_hex_is_no_approval(self):
        s = self.service(constants={"HEX_RUNS": ["/usr/bin/true"], "APPROVAL_CHECK_S": 0.05})
        self.hex_says(s)
        wait_for(s.notices)
        for state in ("stopped", "starting", "active"):
            self.hex_says(s, state=state)
            time.sleep(0.3)
        self.assertEqual(len(s.notices()), 1)
        self.assertNotIn("is approved", s.log())

    def test_nothing_is_told_after_a_crash_of_hex(self):
        s = self.service(constants={"APPROVAL_CHECK_S": 0.05, "HEX_RUNS": ["/usr/bin/false"]})
        self.hex_says(s)
        time.sleep(0.5)
        self.assertEqual(s.notices(), [])

    def test_files_that_hex_changes_during_the_check_are_read_again(self):
        change = """for f in "$HOME/Library/Application Support/hex/personal-commands.json"; do
                        [ -e "$f" ] && sed -i "" s/active/starting/ "$f"; done; true"""
        s = self.service(constants={"HEX_RUNS": ["/bin/sh", "-c", change], "APPROVAL_CHECK_S": 0.05})
        folder = self.hex_says(s)

        def changed():
            with open(os.path.join(folder, "personal-commands.json")) as f:
                return "starting" in f.read()
        wait_for(changed)
        time.sleep(0.5)
        self.assertEqual(s.notices(), [])

    def test_a_config_that_was_never_approved_is_told_once_at_first(self):
        s = self.service(constants={"HEX_RUNS": ["/usr/bin/true"], "APPROVAL_CHECK_S": 0.05})
        os.remove(os.path.join(self.hex_says(s), "transform-trust.json"))
        wait_for(s.notices)
        time.sleep(0.5)
        self.assertEqual(len(s.notices()), 1)

    def test_an_approval_that_cannot_be_read_is_not_told(self):
        s = self.service(constants={"HEX_RUNS": ["/usr/bin/true"], "APPROVAL_CHECK_S": 0.05})
        trust = os.path.join(self.hex_says(s, approved="b2"), "transform-trust.json")
        os.chmod(trust, 0)
        time.sleep(0.4)
        self.assertEqual(s.notices(), [])
        self.assertLessEqual(s.log().count("cannot check the approval"), 1)

    def test_nothing_is_told_when_hex_waits_for_nothing_of_ours(self):
        s = self.service(constants={"HEX_RUNS": ["/usr/bin/true"], "APPROVAL_CHECK_S": 0.05})
        time.sleep(0.3)  # no files of Hex
        for state in ({"approved": "b2"}, {"id": "other"}, {"permissions": False}, {"state": "stopped"},
                      {"state": "starting"}, {"chosen": "other"}):
            self.hex_says(s, **state)
            time.sleep(0.3)
        os.remove(os.path.join(self.hex_says(s, approved="b2"), "settings.json"))
        self.hex_file(s, "transform-trust.json", {"approved": "a1"})
        time.sleep(0.3)
        folder = self.hex_says(s, approved="b2")
        for broken in ("", "[]", "{\"permissions\": 1}", "\x00"):
            with open(os.path.join(folder, "personal-commands.json"), "w") as f:
                f.write(broken)
            time.sleep(0.2)
        self.assertEqual(s.notices(), [])
        self.assertNotIn("Traceback", s.log())
        self.hex_says(s)  # the check still runs
        wait_for(s.notices)


class ClaudeFails(ServiceTest):
    """Without Codex: what is pasted is the rules' text."""

    def test_a_refusal_gives_the_rules_text_at_once(self):
        s = self.service(plan={"answer": "refuse", "text": "You've hit your weekly limit"})
        s.wait_until_warm()
        self.partial(s)
        self.assertEqual(len(s.asked()), 1)  # asking again would be refused again
        self.assertIn("Claude failed: limit (You've hit your weekly limit)", s.log())

    def test_the_rules_text_is_a_partial_cleanup(self):
        s = self.service(plan={"answer": "refuse", "text": "Not logged in"}, files={
            "cleanup_rules.py": THE_RULES + "\ndef clean(text): return 'Partly clean.', ['other']\n"})
        self.assertEqual(s.post("um partly clean"), (200, "partial", "<final>Partly clean.</final>"))

    def test_a_hanging_worker_is_stopped(self):
        s = self.service(plan={"answer": "hang"}, constants=HASTY)
        s.wait_until_ready()
        self.partial(s)
        pid = wait_for(s.asked)[0]
        wait_for(lambda: not alive(pid))

    def test_a_dead_worker_is_replaced_by_the_spare(self):
        s = self.service(plan={"answer": "die", "text": "crashed", "times": 1})
        s.wait_until_ready()
        self.assertEqual(s.post(FLAGGED), (200, "claude", f"<final>CLAUDE: {FLAGGED}</final>"))
        self.assertEqual(len(s.asked()), 2)
        self.assertEqual(s.notices(), [])

    def test_claude_is_asked_at_most_twice(self):
        s = self.service(plan={"answer": "die", "text": "error: unknown option '--effort'"})
        s.wait_until_ready()
        self.partial(s)
        self.assertEqual(len(s.asked()), 2)
        self.assertIn("error: unknown option '--effort'", s.log())

    def test_a_passing_error_costs_one_dictation(self):
        s = self.service(plan={"answer": "refuse", "text": "Overloaded"})
        self.partial(s)
        s.plan()
        self.assertEqual(s.post(FLAGGED), (200, "claude", f"<final>CLAUDE: {FLAGGED}</final>"))

    def test_dictations_that_are_too_long_do_not_stop_the_cleanup_of_short_ones(self):
        s = self.service(plan={"answer": "hang"}, constants=HASTY)
        s.wait_until_ready()
        for asked in (1, 2, 3):
            wait_for(lambda: s.post(FLAGGED + " It works." * 40)[1] == "partial" and len(s.asked()) >= asked)
        s.plan()
        wait_for(lambda: s.post(FLAGGED)[1] == "claude", seconds=20)

    def test_a_slow_start_is_no_outage_even_if_the_person_keeps_dictating(self):
        # Each dictation waits 0.5 s, and a worker needs longer to start than several of them.
        s = self.service(plan={"start-delay": 2.5}, constants={"MAX_WAIT_S": 0.5, "LONGEST_WAIT_S": 0.5})
        self.partial(s)
        wait_for(lambda: s.post(FLAGGED)[1] == "claude", seconds=20)
        self.assertLessEqual(len(s.started()), 3)  # the first ones were kept

    def test_no_second_try_without_time_for_it(self):
        s = self.service(plan={"answer": "die", "delay": 1}, constants={"BACKUP_NEEDS_S": 11.5})
        s.wait_until_ready()
        self.partial(s)
        self.assertEqual(len(s.asked()), 1)

    def test_one_bad_byte_does_not_lose_the_answer(self):
        s = self.service(plan={"answer": "bad-bytes"})
        self.assertEqual(s.post(FLAGGED), (200, "claude", f"<final>CLAUDE: {FLAGGED}</final>"))

    def test_a_missing_claude_leaves_the_rules_running(self):
        s = self.service(env={"OPEN_MIC_CLAUDE": "/nonexistent/claude"}, constants={"FOLDERS": []})
        self.assertEqual(s.post(RULED)[1], "rules")
        self.partial(s)
        self.assertIn("/nonexistent/claude", s.log())
        self.assertIsNone(s.proc.poll())

    def test_a_moved_claude_is_found_again(self):
        s = self.service(env={"OPEN_MIC_CLAUDE": "/nonexistent/claude"},
                         constants={"FOLDERS": ["~/.local/bin"], "RECHECK_S": 0})
        self.partial(s)
        folder = os.path.join(s.home, ".local", "bin")
        os.makedirs(folder)
        shutil.copy(os.path.join(FAKES, "claude"), folder)
        self.assertEqual(s.post(FLAGGED)[1], "claude")
        self.assertIn("using " + os.path.join(folder, "claude"), s.log())

    def test_a_script_claude_finds_the_programs_it_needs(self):
        s = self.service(env={"OPEN_MIC_PATH": "/first folder:/second"})
        self.assertEqual(s.post(FLAGGED)[1], "claude")
        self.assertTrue(s.model_log()[0].endswith(f"PATH=/first folder:/second:{FAKES}:/usr/bin:/bin"))

    def test_a_bug_in_the_rules_sends_the_words_to_claude(self):
        broken = THE_RULES + "\ndef clean(text): raise KeyError(text)\n"
        s = self.service(files={"cleanup_rules.py": broken})
        self.assertEqual(s.post(RULED), (200, "claude", f"<final>CLAUDE: {RULED}</final>"))
        s.plan(answer="refuse", text="overloaded")
        self.partial(s, RULED)
        self.assertIn("rules-error KeyError", s.log())
        self.assertNotIn("logs", s.log())


class ClaudesAnswer(ServiceTest):
    """What the service accepts from a model. A bad answer is asked for once more."""
    LONG = "I guess we should review the plan again and send the notes to the team before the call."

    @classmethod
    def setUpClass(cls):
        cls.shared = Service()

    @classmethod
    def tearDownClass(cls):
        cls.shared.stop()

    def said(self, answer, text=FLAGGED):
        self.shared.plan(answer="say", text=answer)
        status, source, out = self.shared.post(text)
        self.assertEqual(status, 200)
        return source, out

    def test_accepted(self):
        for answer, final in (
                ("<final>\nIt was really slow.\n</final>\n", "It was really slow."),
                ("<final>Wrap it in <final> and </final> tags.</final>", "Wrap it in <final> and </final> tags."),
                ("<final>1. One\n2. Two</final>", "1. One\n2. Two")):
            self.assertEqual(self.said(answer), ("claude", f"<final>{final}</final>"))

    def test_rejected(self):
        for answer in ("I can't help with that.", "", "<final>It was", "Sure! <final>It was slow.</final>",
                       "<final>It was slow.</final> I removed a filler.",
                       "<final>It was slow.</final>\n<final>It was really slow.</final>",
                       "<final></final>", "<final> \n</final>",
                       "<final>" + "It was really slow. " * 40 + "</final>"):
            self.assertEqual(self.said(answer), ("partial", f"<final>{FLAGGED}</final>"), answer)

    def test_curly_quotes_are_made_straight_unless_the_dictation_has_them(self):
        answer = "<final>It’s “really” slow.</final>"
        self.assertEqual(self.said(answer), ("claude", "<final>It's \"really\" slow.</final>"))
        self.assertEqual(self.said(answer, "It’s like really slow."), ("claude", answer))

    def test_most_of_a_long_dictation_may_not_disappear(self):
        source, out = self.said("<final>Review the plan.</final>", self.LONG)
        self.assertEqual(source, "partial")
        self.assertIn("send the notes to the team before the call", out)
        self.assertEqual(self.said("<final>We should review the plan again.</final>", self.LONG)[0], "claude")

    def test_a_second_answer_can_be_good(self):
        self.shared.wait_until_ready()
        for _ in range(2):  # also shortly after the first bad answer
            self.shared.plan(answer="say", text="I can't help with that.", times=1)
            self.assertEqual(self.shared.post(FLAGGED), (200, "claude", f"<final>CLAUDE: {FLAGGED}</final>"))

    def test_a_cut_may_remove_most(self):
        text = self.LONG + " Scratch that. Call Ben."
        self.assertEqual(self.said("<final>Call Ben.</final>", text), ("claude", "<final>Call Ben.</final>"))

    def test_a_cut_may_not_remove_a_sentence_further_back(self):
        contract = "Keep the signed contract in the client folder."
        text = contract + " Send the draft, never mind that, send the invoice."
        source, out = self.said("<final>Send the invoice.</final>", text)
        self.assertEqual(source, "partial")
        self.assertIn(contract, out)
        for said, answer in (
                ("Archive the signed contract. Cancel lunch. Never mind that. Keep the receipt.", "Keep the receipt."),
                ("Archive the signed contract. Cancel tomorrow's planning meeting. Never mind that. "
                 "Email the contract to Maya.", "Email the contract to Maya."),
                ("Call Jo. Cancel tomorrow's planning meeting. Never mind that. Keep the original schedule.",
                 "Keep the original schedule."),
                # Words that other sentences have too do not show that this one is still there.
                ("Send the invoice to Anna. Send the contract to Ben. Never mind that. Send the slides to Carla.",
                 "Send the slides to Carla."),
                # What follows the command replaces what was taken back.
                ("Never mind that, the insurance expires on Monday. Call them today.", "Call them today."),
                ("Buy milk for Anna. Send me the slides and the video. Never mind the video.", "Send me the slides."),
                ("Send the draft to Eva, never mind that, send it to Max and tell him the deadline is Tuesday. Thanks.",
                 "Thanks."),
                # A sentence that only sounds like a remark, a clause without a comma, another sentence on the same thing.
                ("I said yes to Tom. The parcel arrives on Monday. Never mind that. It arrives on Friday.",
                 "The parcel arrives on Friday."),
                ("The demo is ready. Never mind the budget but please tell Lisa the deadline is Friday.", "The demo is ready."),
                ("The video is great. Send me the slides and the video. Never mind the video.", "Send me the slides."),
                ("The car is fixed. It was ninety dollars. Delete the last sentence. I can drive you.", "I can drive you.")):
            self.assertEqual(self.said(f"<final>{answer}</final>", said)[0], "partial", said)
        for text, answer in (
                (text, contract + " Send the invoice."),
                ("Send the itinerary to Dr. Chen before lunch on Monday. Never mind that. Keep the invoice.", "Keep the invoice."),
                ("Okay, so. Book the hotel in Lisbon. The train is late. Never mind that. It is on time.",
                 "Book the hotel in Lisbon. The train is on time."),
                ("The demo went well. The client wants a discount. Delete the last sentence. The contract is almost ready.",
                 "The demo went well. The contract is almost ready."),
                ("Send me the slides and the video. Actually, never mind the video.", "Send me the slides."),
                ("Call the plumber. Call the painter. Never mind the painter.", "Call the plumber."),
                ("The hotel is booked. Breakfast is included. I made a mistake. Scratch that. Parking costs extra.",
                 "The hotel is booked. Parking costs extra."),
                ("The hotel is booked. Breakfast is included. Delete that. Let me try again. Parking costs extra.",
                 "The hotel is booked. Parking costs extra."),
                ("Move the launch to March. On second thought, never mind that. Keep April.", "Keep April."),
                ("The app crashes on startup. Never mind that. Let me think. The app crashes after login.",
                 "The app crashes after login."),
                ("The release is on Monday. That's not right, scratch that. We release on Wednesday.",
                 "We release on Wednesday."),
                ("It costs twenty dollars. The shipping is free. Never mind that, shipping is five dollars.",
                 "It costs $20. Shipping is $5."),
                ("Number one, milk. Number two, eggs. Number three, never mind that. Number three, butter.",
                 "1. Milk\n2. Eggs\n3. Butter"),
                ("The launch moves to Friday next week. Oh, wait. Never mind that. Ask Sam.", "Ask Sam."),
                ("Tell Anna about the budget. If you have time, call me. Never mind that. Book a room.",
                 "Tell Anna about the budget. Book a room."),
                ("Can you review the pull request today? Also merge the hotfix. Never mind the hotfix, it is already merged.",
                 "Can you review the pull request today? The hotfix is already merged."),
                ("Buy milk. Book a table for Friday. Never mind the table. Call Dana.", "Buy milk. Call Dana."),
                ("Water the plants. Wash the windows. Never mind the second one. Call the babysitter.",
                 "Water the plants. Call the babysitter."),
                ("The kickoff is confirmed. The painters come on Tuesday. That's a bad idea. Never mind that. Lunch is at noon.",
                 "The kickoff is confirmed. Lunch is at noon."),
                ("The client called. He is a fool. That's too harsh. Delete the last sentence. Call him back.",
                 "The client called. Call him back.")):
            self.assertEqual(self.said(f"<final>{answer}</final>", text), ("claude", f"<final>{answer}</final>"))

    def test_delete_the_last_sentence_goes_with_its_sentence_or_not_at_all(self):
        demo = "The demo went well. The client wants a discount. Delete the last sentence. We met last week."
        readme = "Update the README, it is like really old. Delete the last sentence. Then push it."
        for text, answer in (
                (demo, "The demo went well. The client wants a discount. We met last week."),
                (demo, "The demo went well. Delete the last sentence. We met last week."),
                (readme, "Then push it."), (readme, "Update the README, it is really old. Then push it."),
                ("It was like really cold. Please remove the last line.", "It was really cold."),
                ("The meeting is at three. Delete the last part. Bring the slides.", "The meeting is at 3. Bring the slides.")):
            self.assertEqual(self.said(f"<final>{answer}</final>", text)[0], "partial", answer)
        for text, answer in (
                (demo, "The demo went well. We met last week."), (demo, demo),
                ("The car is fixed. It was ninety dollars. Delete the last sentence. I can drive you.",
                 "The car is fixed. I can drive you."),
                ("I'll ask Tom. I don't know what to do. Delete the last sentence. Call me tonight.",
                 "I'll ask Tom. Call me tonight."),
                ("I booked a table for eight. The food is, like, terrible there. Delete the last sentence. See you at seven.",
                 "I booked a table for eight. See you at 7."),
                ("The car is fixed. It cost a fortune. The paint is new. Delete the last two sentences. I can drive you.",
                 "The car is fixed. I can drive you."),
                ("The meeting is at three. Delete the last part. It's at four.", "The meeting is at 4."),
                ("The budget is twenty thousand dollars. Remove the last bit, thirty thousand.", "The budget is $30,000."),
                ("Open the doc. Delete the last line, no, the last paragraph. Send it to Tom.",
                 "Open the doc. Delete the last paragraph. Send it to Tom."),
                ("I'll come at five with Anna. Remove the last bit. Save me a seat.", "I'll come at five. Save me a seat."),
                (readme, "Update the README, it is really old. Delete the last sentence. Then push it.")):
            self.assertEqual(self.said(f"<final>{answer}</final>", text), ("claude", f"<final>{answer}</final>"))

    def test_correct_answers_to_commands_and_wrong_ones(self):
        roof = "The roof leaks. The gutter is bent. Never mind the last sentence. The roofer comes at noon."
        taxi = "The taxi is late. I'll be there in a minute. Delete the last sentence. Order without me."
        bill = "The kitchen is painted. The bill came to four hundred dollars. Delete the last sentence. We can move in."
        desk = "Send Kim the contract. Never mind the mess on my desk. The keys are in the drawer."
        cake = "Rob called. Sorry, I can't make it. The cake is ready. Delete the last sentence. Bring plates."
        for text, answer in (
                (roof, "The roof leaks. The gutter is bent. The roofer comes at noon."), (taxi, "Order without me."),
                (bill, "The kitchen is painted. The bill came to $400. We can move in."), (cake, "Rob called. Bring plates."),
                (desk, "The keys are in the drawer."),
                ("The demo for Kim moved to Friday because the video is late. Never mind the video. Call me.", "Call me.")):
            self.assertEqual(self.said(f"<final>{answer}</final>", text)[0], "partial", answer)
        for text, answer in (
                (roof, "The roof leaks. The roofer comes at noon."), (taxi, "The taxi is late. Order without me."),
                (bill, "The kitchen is painted. We can move in."),
                ("The shop is closed. I bought bread. Delete that sentence. We need butter.", "The shop is closed. We need butter."),
                ("The shop is closed. I bought bread. Scratch that part. We need butter.", "The shop is closed. We need butter."),
                ("The shop is closed. I bought bread. Get rid of the last sentence. We need butter.",
                 "The shop is closed. We need butter."),
                ("The shop is closed. I bought bread. Delete last sentence. We need butter.", "The shop is closed. We need butter."),
                ("The meeting is on Monday. That's the wrong day. Delete that. Lunch is at noon on Friday.",
                 "Lunch is at noon on Friday."),
                ("The kitchen is painted. It cost a fortune. I think that's wrong. Delete the last sentence. We can move in.",
                 "The kitchen is painted. We can move in."),
                ("The meeting is at three. Delete the last part. It's at three thirty.", "The meeting is at 3:30."),
                ("The sink is leaking. Water is everywhere. Delete the last sentence, please. Call the plumber.",
                 "The sink is leaking. Call the plumber."),
                ("The sink is leaking. Water is everywhere. Never mind that, thanks. Call the plumber.",
                 "The sink is leaking. Call the plumber."),
                ("The plan is stupid. That sounds harsh, scratch that. We need more details.", "We need more details."),
                ("Offer them fifty euros for the table, scratch that, make it sixty euros.",
                 "Offer them 60 euros for the table."),
                ("The taxi is late. I'm really sorry. Delete the last sentence. Order without me.",
                 "The taxi is late. Order without me."),
                ("The shop is closed. I bought bread. Delete the last sentence I just said. We need butter.",
                 "The shop is closed. We need butter."),
                ("Order pizza. Order wine. Delete the last sentence, I mean the one about wine. Get drinks.",
                 "Order pizza. Get drinks."),
                ("The oven is hot. The bread is in. It smells great. Remove the last 2 sentences. The soup is on.",
                 "The oven is hot. The soup is on."),
                ("Invite Paul and Rita. Never mind Rita. Set the table for five.", "Invite Paul. Set the table for five."),
                ("The hotel is booked. The meeting starts at two. Never mind that. Three o'clock. Pack light.",
                 "The hotel is booked. The meeting starts at 3. Pack light.")):
            self.assertEqual(self.said(f"<final>{answer}</final>", text), ("claude", f"<final>{answer}</final>"))
        for text in ("I love you. I miss you. Delete the last two sentences.", "I hate Mondays. I take that back.",
                     "I hate Mondays. Delete the last sentence, please.", "I hate Mondays. That's wrong. Delete that."):
            self.assertEqual(self.said("<final></final>", text), ("claude", "<final></final>"), text)
        for text in ("The newsletter looks good. Delete the last line.", "Call Ann. Call Bob. Delete the last sentence.",
                     "I'll come at five with Anna. Delete the last part."):
            self.assertEqual(self.said("<final></final>", text)[0], "partial", text)

    def test_answers_after_several_commands_and_short_remarks(self):
        sink = "The sink is leaking. Water is everywhere. "
        kept = "The sink is leaking. Water is everywhere. Call the plumber."
        twice = ("The taxi is late. The bus is full. Delete the last sentence. The train runs. The tram is stuck. "
                 "Delete the last sentence. Order without me.")
        anna = "The taxi is late. The bus is full. Delete the last sentence. Tell Anna to delete the last sentence."
        for text, answer in (
                (sink + "Delete the last sentence, please. Call the plumber.", kept),
                (sink + "Delete the last sentence, thanks. Call the plumber.", kept),
                (sink + "Delete the last sentence please.", "The sink is leaking. Water is everywhere."),
                (sink + "Delete the last sentence. Call the plumber.", "The sink is leaking and water is everywhere. Call the plumber."),
                (anna, "The taxi is late. The bus is full. Tell Anna to delete the last sentence."),
                (twice, "The taxi is late. The bus is full. The train runs. The tram is stuck. Order without me."),
                (twice, "The taxi is late. The train runs. The tram is stuck. Order without me."),
                (twice, "The taxi is late. Order without me."),
                ("Dinner is at six. Scratch that. Dinner is at seven. Bring wine. Delete the last sentence. Bring dessert.",
                 "Dinner is at seven. Bring wine. Bring dessert."),
                ("The shop is closed. I bought bread. We need butter. Scratch that. Scratch that. Call me.", "Call me."),
                ("The office is closed. Lunch is in May. Wrong month. Scratch that. Lunch is in June.", "Lunch is in June."),
                ("The office is closed. Ship it to Rome. Not today. Scratch that. Ship it to Milan.", "Ship it to Milan.")):
            model, pasted = self.said(f"<final>{answer}</final>", text)
            self.assertEqual(model, "partial", answer)
            self.assertNotEqual(pasted, f"<final>{answer}</final>")
        for text, answer in (
                (twice, "The taxi is late. The train runs. Order without me."),
                (anna, "The taxi is late. Tell Anna to delete the last sentence."),
                ("Dinner is at six. Scratch that. Dinner is at seven. Bring wine. Delete the last sentence. Bring dessert.",
                 "Dinner is at 7. Bring dessert."),
                ("The shop is closed. I bought bread. We need butter. Scratch that. Scratch that. Call me.",
                 "The shop is closed. Call me."),
                # Said twice it can also be one command.
                ("The shop is closed. I bought bread. We need butter. Scratch that. Scratch that. Call me.",
                 "The shop is closed. I bought bread. Call me."),
                ("The shop is closed. I bought bread. No, scratch that. Delete that. We need butter.", "We need butter."),
                ("The office is closed. Lunch is in May. Wrong month. Scratch that. Lunch is in June.",
                 "The office is closed. Lunch is in June."),
                ("The office is closed. Ship it to Rome. Not Rome. Scratch that. Ship it to Milan.",
                 "The office is closed. Ship it to Milan."),
                ("The office is closed. The price is up. Too negative. Scratch that. The price moved.",
                 "The office is closed. The price moved.")):
            self.assertEqual(self.said(f"<final>{answer}</final>", text), ("claude", f"<final>{answer}</final>"))

    def test_taking_everything_back_pastes_nothing(self):
        s = self.service(plan={"answer": "say", "text": "<final></final>"})
        with open(os.path.join(s.dir, "cleanup-prompt.txt")) as f:
            commands = re.findall(r'"([a-z ]+ that)"', f.read().split("delete the sentence")[0])  # the model obeys each of them
        self.assertEqual(len(commands), 8, commands)
        for text in [f"If you have time, call me. {command.capitalize()}." for command in commands] + [
                "Let's move it to Friday, because Sam is away. No, forget that, please.", "Never mind that.",
                "So the build is broken. Hang on, scratch that. Scratch that.", "So the build is broken and scratch that",
                "I hate Mondays. Delete the last sentence.", "I hate Mondays. No, never mind the last sentence."]:
            self.assertEqual(s.post(text), (200, "claude", "<final></final>"), text)
        time.sleep(0.5)
        self.assertEqual(s.notices(), [])  # it was a good answer
        self.assertNotIn("failed", s.log())

    def test_an_empty_answer_never_loses_other_dictations(self):
        for text in ("The call is on Monday. Scratch that. Tuesday.", "The old page is still up, delete that?",
                     "I will not forget that.", self.LONG, "He looked at the page and told me: delete that.",
                     'She read it twice and said, "cut that."', "Open the old file and delete that.",
                     "The launch moves to Friday. Sam will call the client. If you have time, call me. Scratch that.",
                     "Delete the last sentence.",
                     "I'll come at five with Anna. Cut the last part."):
            source, out = self.said("<final></final>", text)
            self.assertEqual(source, "partial", text)
            self.assertIn(text.split()[-1], out)


class TimeLimit(ServiceTest):
    """With the values a user gets: the person never waits long, whatever the models do."""

    def test_no_dictation_waits_longer_than_the_limit(self):
        real = load_service()
        self.assertLessEqual(real.MAX_WAIT_S, 1.5)
        self.assertLessEqual(real.LONGEST_WAIT_S, 2.5)
        self.assertLessEqual(real.BACKUP_NEEDS_S, real.MAX_WAIT_S / 2)  # or Codex would never get its turn
        constants = {"MAX_WAIT_S": real.MAX_WAIT_S, "LONGEST_WAIT_S": real.LONGEST_WAIT_S}
        for plan in ({"answer": "hang"}, {"answer": "flood"}, {"answer": "deaf"}, {"start-delay": 30}):
            with self.subTest(plan):
                s = self.codex_service(plan=plan, codex={"answer": "hang"}, constants=constants)
                for text in (FLAGGED, FLAGGED, "It was like really slow." + " It is a test." * 5000):
                    started = time.time()
                    self.partial(s, text)
                    self.assertLess(time.time() - started, 5)  # 2.5 and room for a busy Mac

    def test_within_that_limit_codex_still_answers_what_claude_refused(self):
        real = load_service()
        s = self.codex_service(plan={"answer": "refuse", "text": "Overloaded", "delay": 0.2}, codex={"delay": 0.2},
                               constants={"MAX_WAIT_S": real.MAX_WAIT_S, "LONGEST_WAIT_S": real.LONGEST_WAIT_S})
        self.assertEqual(s.post(FLAGGED), (200, "codex", f"<final>CODEX: {FLAGGED}</final>"))
        self.assertIn("Claude failed: refused (Overloaded)", s.log())

    def test_the_time_that_a_dictation_gets_by_its_length(self):
        real, given = load_service(), []

        def ask_models(text, deadline, accept):
            given.append(round(deadline - started, 2))
            raise real.ModelError("timeout")
        real.ask_models = ask_models
        for words in (5, 40, 90, 140, 900):
            started = real.now()
            real.clean(FLAGGED + " It" * (words - 5), started)
        self.assertEqual(given, [1.5, 1.5, 2.0, 2.5, 2.5])

    def test_long_dictations_get_more_time_up_to_a_maximum(self):
        s = self.service(plan={"answer": "hang"}, constants={
            "MAX_WAIT_S": 0.5, "WAIT_PER_WORD_S": 0.02, "LONGEST_WAIT_S": 2.5, "RECHECK_S": 0})
        took = []
        for words in (1, 80, 1000):
            self.partial(s, FLAGGED + " It works." * (words // 2))
            took.append(float(re.findall(r"rules text after ([\d.]+) s", s.log())[-1]))
        for seconds, expected in zip(took, (0.5, 1.4, 2.5)):
            self.assertGreaterEqual(seconds, expected - 0.1)
            self.assertLess(seconds, expected + 0.8)


class Fallback(ServiceTest):
    """Claude first, then Codex, then the rules' own text."""
    BY_CLAUDE = (200, "claude", f"<final>CLAUDE: {FLAGGED}</final>")
    BY_CODEX = (200, "codex", f"<final>CODEX: {FLAGGED}</final>")

    def test_codex_is_not_asked_while_claude_answers(self):
        s = self.codex_service()
        for _ in range(3):
            s.wait_until_warm()
            time.sleep(0.5)
            self.assertEqual(s.post(FLAGGED), self.BY_CLAUDE)
        self.assertEqual(s.asked("codex"), [])

    def test_codex_answers_the_dictation_that_claude_refused(self):
        for text in ("You've hit your weekly limit", "Overloaded"):
            s = self.codex_service(plan={"answer": "refuse", "text": text})
            self.assertEqual(s.post(FLAGGED), self.BY_CODEX)

    def test_codex_takes_over_when_claude_ends_or_gives_a_bad_answer(self):
        for plan in ({"answer": "die", "text": "crashed"}, {"answer": "say", "text": "I can't help."}):
            s = self.codex_service(plan=plan)
            self.assertEqual(s.post(FLAGGED), self.BY_CODEX)
            self.assertEqual(len(s.asked()), 1)

    def test_after_a_failure_claude_is_left_alone_for_a_while(self):
        s = self.codex_service(plan={"answer": "refuse", "text": "You've hit your weekly limit"})
        for _ in range(4):
            self.assertEqual(s.post(FLAGGED), self.BY_CODEX)
        self.assertEqual(len(s.asked()), 1)

    def test_claude_is_checked_with_a_dictation_that_codex_answers(self):
        s = self.codex_service(plan={"answer": "refuse", "text": "Overloaded"}, constants={"RECHECK_S": 0, "TROUBLE_S": 0})
        self.assertEqual(s.post(FLAGGED), self.BY_CODEX)
        s.plan(delay=2)  # it works again, but Codex is faster this time
        s.wait_until_ready("codex")
        self.assertEqual(s.post(FLAGGED), self.BY_CODEX)
        self.assertEqual(len(s.asked()), 2)
        s.plan()
        time.sleep(3)
        asked = len(s.asked("codex"))
        self.assertEqual(s.post(FLAGGED), self.BY_CLAUDE)  # the late answer proved it healthy
        self.assertEqual(len(s.asked("codex")), asked)

    def test_a_slow_answer_costs_one_dictation_and_then_codex_is_asked_too(self):
        s = self.codex_service(plan={"answer": "hang"}, constants={"MAX_WAIT_S": 4, "LONGEST_WAIT_S": 4})
        self.partial(s)
        self.assertEqual(s.asked("codex"), [])
        self.assertEqual(s.post(FLAGGED), self.BY_CODEX)
        self.assertEqual(len(s.asked()), 2)
        time.sleep(4.5)  # now Claude's second timeout is known
        self.assertEqual(s.post(FLAGGED), self.BY_CODEX)
        self.assertEqual(len(s.asked()), 2)

    def test_after_a_late_failure_codex_is_asked_too_for_a_while(self):
        limits = {"MAX_WAIT_S": 1.5, "LONGEST_WAIT_S": 1.5}
        for late in ({"answer": "hang"}, {"answer": "say", "text": "Sure!", "delay": 1},
                     {"answer": "refuse", "text": "Overloaded", "delay": 1}, {"answer": "die", "delay": 1}):
            with self.subTest(late):
                s = self.codex_service(plan=late, constants=limits)
                self.partial(s)  # too late to ask Codex
                s.plan()
                s.plan("codex", delay=1)
                self.assertEqual(s.post(FLAGGED), self.BY_CLAUDE)
                s.plan(**late)  # it is late only now and then
                s.plan("codex")
                wait_for(lambda: s.log().count("claude is ready") == 4)
                self.assertEqual(s.post(FLAGGED), self.BY_CODEX)

    def test_codex_may_repair_its_own_connection(self):
        lost = {"responseStreamDisconnected": {"httpStatusCode": None}}
        s = self.codex_service(plan={"answer": "refuse", "text": "Overloaded"}, codex={
            "answer": "reconnect", "text": "Reconnecting... 1/5", "info": lost, "delay": 0.5})
        self.assertEqual(s.post(FLAGGED), self.BY_CODEX)

    def test_codex_answers_while_claude_is_still_starting(self):
        s = self.codex_service(plan={"start-delay": 30}, constants={"READY_AFTER_S": 60})
        self.assertEqual(s.post(FLAGGED), self.BY_CODEX)

    def test_a_claude_that_never_says_it_is_ready_still_counts_as_ready(self):
        s = self.codex_service(plan={"ready": False}, constants={"READY_AFTER_S": 1}, codex={"answer": "hang"})
        time.sleep(1.5)
        self.assertEqual(s.post(FLAGGED), self.BY_CLAUDE)
        self.assertEqual(s.asked("codex"), [])

    def test_a_claude_that_never_says_it_is_ready_answers_quick_dictations_too(self):
        s = self.service(plan={"ready": False}, constants={"READY_AFTER_S": 2, "MAX_WAIT_S": 1.5, "LONGEST_WAIT_S": 1.5})
        time.sleep(2)
        for _ in range(5):  # from the third on, the workers are new
            self.assertEqual(s.post(FLAGGED), self.BY_CLAUDE)

    def test_when_both_fail_the_rules_text_comes_at_once(self):
        refuse = {"answer": "refuse", "text": "You've hit your usage limit"}
        s = self.codex_service(plan=refuse, codex=refuse, constants={"RECHECK_S": 8})
        self.partial(s)
        failed = time.time()
        for _ in range(3):
            self.partial(s)
        took = [float(x) for x in re.findall(r"rules text after ([\d.]+) s", s.log())]
        self.assertLess(max(took[1:]), 0.3)
        self.assertEqual((len(s.asked()), len(s.asked("codex"))), (1, 1))
        s.plan()
        wait_for(lambda: s.post(FLAGGED) == self.BY_CLAUDE)
        self.assertGreater(time.time() - failed, 7)

    def test_every_way_codex_can_fail_gives_the_rules_text(self):
        for codex, words in (
                ({"answer": "refuse", "text": "try later", "info": "usageLimitExceeded"}, "limit (try later)"),
                ({"answer": "refuse", "text": "x", "info": {"httpConnectionFailed": {"httpStatusCode": 429}}}, "limit"),
                ({"answer": "refuse", "text": "x", "info": "unauthorized"}, "signed-out"),
                ({"answer": "reconnect", "text": "x", "info": "usageLimitExceeded", "delay": 60}, "limit"),
                ({"answer": "failed", "text": "server broke"}, "refused (server broke)"),
                ({"answer": "die", "text": "panicked"}, "panicked"),
                ({"answer": "say", "text": "Sure, done."}, "no single <final> block"),
                ({"answer": "say", "text": ""}, "no single <final> block"),
                ({"start": "exit", "text": "bad config"}, "bad config"),
                ({"start": "refuse", "text": "no such model"}, "no such model")):
            with self.subTest(codex):
                s = self.codex_service(plan={"answer": "refuse", "text": "Overloaded"}, codex=codex)
                self.partial(s)
                wait_for(lambda: words in s.log())
                self.assertNotIn("Traceback", s.log())
                self.assertEqual(s.post(RULED)[1], "rules")

    def test_a_missing_codex_changes_nothing_for_claude(self):
        s = self.service(env={"OPEN_MIC_CODEX": "/nonexistent/codex"}, constants={"FOLDERS": []})
        s.wait_until_ready()
        self.assertEqual(s.post(FLAGGED), self.BY_CLAUDE)
        s.plan(answer="refuse", text="Overloaded")
        self.partial(s)

    def test_codex_has_its_own_settings_and_shares_only_the_sign_in(self):
        s = self.codex_service()
        folder = os.path.join(s.home, "Library", "Caches", "open-mic", "codex")
        self.assertTrue(s.model_log("codex")[0].endswith("CODEX_HOME=" + folder))
        self.assertEqual(os.readlink(os.path.join(folder, "auth.json")), os.path.join(s.home, ".codex", "auth.json"))
        self.assertEqual(os.stat(folder).st_mode & 0o77, 0)
        self.assertFalse(os.path.exists(os.path.join(s.home, ".codex")))

    def test_codex_gets_the_prompt_and_the_dictation_but_no_tools(self):
        s = self.codex_service(plan={"answer": "refuse", "text": "Overloaded"})
        self.assertEqual(s.post(FLAGGED), self.BY_CODEX)
        sent = {m["method"]: m.get("params") for m in s.seen("codex")}
        with open(os.path.join(s.dir, "cleanup-prompt.txt")) as f:
            self.assertEqual(sent["thread/start"], {
                "model": "gpt-6-luna", "serviceTier": "priority", "baseInstructions": f.read(),
                "ephemeral": True, "approvalPolicy": "never", "sandbox": "read-only"})
        self.assertEqual(sent["turn/start"]["effort"], "none")
        self.assertEqual([part["text"] for part in sent["turn/start"]["input"]],
                         [f"<transcript>\n{FLAGGED}\n</transcript>"])
        with open(os.path.join(s.home, "Library", "Caches", "open-mic", "codex", "config.toml")) as f:
            settings = dict(line.strip().split(" = ") for line in f if " = " in line)
        self.assertEqual(settings.pop("web_search"), '"disabled"')
        self.assertEqual(set(settings.values()), {"false"})
        self.assertLessEqual({"shell_tool", "unified_exec", "apps", "plugins", "hooks", "browser_use", "computer_use",
                              "multi_agent", "memories", "include_environment_context"}, set(settings))

    def test_changed_settings_and_a_replaced_link_are_put_back(self):
        s = self.codex_service(plan={"answer": "refuse", "text": "Overloaded"})
        folder = os.path.join(s.home, "Library", "Caches", "open-mic", "codex")
        settings, login = os.path.join(folder, "config.toml"), os.path.join(folder, "auth.json")
        with open(settings) as f:
            before = f.read()
        with open(settings, "a") as f:
            f.write("shell_tool = true\n")
        os.remove(login)
        with open(login, "w") as f:
            f.write("{}")
        self.assertEqual(s.post(FLAGGED), self.BY_CODEX)  # a new worker starts after it
        wait_for(lambda: len(s.started("codex")) == 3)
        with open(settings) as f:
            self.assertEqual(f.read(), before)
        self.assertTrue(os.path.islink(login))

    def test_every_model_process_ends_with_the_service(self):
        for number in (15, 9):
            with self.subTest(signal=number):
                s = self.codex_service()
                s.wait_until_warm()
                s.proc.send_signal(number)
                s.proc.wait(10)
                wait_for(lambda: not any(alive(p) for p in s.started() + s.started("codex")))


class Notices(ServiceTest):
    def test_one_notice_per_outage_in_plain_words(self):
        for text, words in (("You're out of usage credits. /model to switch models.", "the Claude usage limit is reached"),
                            ("Invalid API key · Please run /login", "Claude is not signed in")):
            with self.subTest(text):
                s = self.service(plan={"answer": "refuse", "text": text},
                                 constants={"NOTICE_EVERY_S": 0, "RECHECK_S": 0})
                for _ in range(3):
                    self.partial(s)
                wait_for(s.notices)
                self.assertEqual(s.notices(), [f"Dictations get only basic cleanup for now: {words}."])
                s.plan()
                self.assertEqual(s.post(FLAGGED)[1], "claude")
                s.plan(answer="refuse", text=text)
                self.partial(s)
                wait_for(lambda: len(s.notices()) == 2)  # a new outage is told again

    def test_the_person_learns_that_codex_took_over(self):
        s = self.codex_service(plan={"answer": "refuse", "text": "You've hit your weekly limit"})
        for _ in range(3):
            self.assertEqual(s.post(FLAGGED)[1], "codex")
        wait_for(s.notices)
        time.sleep(1)
        self.assertEqual(s.notices(), [
            "The Claude usage limit is reached. Codex cleans up your dictations until that is fixed."])

    def test_the_person_learns_that_claude_fails_every_time(self):
        s = self.codex_service(plan={"answer": "die", "text": "crashed"}, constants={"RECHECK_S": 0, "NOTICE_EVERY_S": 0})
        for number in range(5):
            self.assertEqual(s.post(FLAGGED)[1], "codex")
            wait_for(lambda: s.log().count("ended early") > number)  # Codex may be faster
            if number == 1:
                time.sleep(0.5)
                self.assertEqual(s.notices(), [])
        wait_for(s.notices)
        time.sleep(0.5)
        self.assertEqual(s.notices(), [
            "The Claude command stops with an error. Codex cleans up your dictations until that is fixed."])

    def test_a_second_outage_is_told_again_though_claude_never_came_back(self):
        s = self.codex_service(plan={"answer": "die", "text": "crashed"}, constants={"RECHECK_S": 0, "NOTICE_EVERY_S": 0},
                               codex={"answer": "refuse", "text": "Overloaded"})

        def basic():
            return [n for n in s.notices() if n.startswith("Dictations get only basic cleanup")]
        for outage in (1, 2):
            s.plan("codex", answer="refuse", text="Overloaded")
            for _ in range(4):
                self.partial(s)
            wait_for(lambda: len(basic()) >= outage)
            time.sleep(0.3)
            self.assertEqual(len(basic()), outage)
            s.plan("codex")
            self.assertEqual(s.post(FLAGGED)[1], "codex")

    def test_a_codex_that_needs_a_sign_in_is_named_too(self):
        s = self.codex_service(plan={"answer": "refuse", "text": "You've hit your weekly limit"},
                               codex={"answer": "refuse", "text": "Please log out and sign in again.", "info": "unauthorized"})
        self.partial(s)
        self.assertEqual(wait_for(s.notices), [
            "Dictations get only basic cleanup for now: the Claude usage limit is reached. Codex is not signed in."])

    def test_a_passing_failure_is_told_only_when_it_lasts(self):
        s = self.service(plan={"answer": "say", "text": "I can't help."})
        for _ in range(2):
            self.partial(s)
        time.sleep(1.5)
        self.assertEqual(s.notices(), [])
        self.partial(s)
        self.assertIn("could not be used", wait_for(s.notices)[0])

    def test_no_second_notice_within_ten_minutes(self):
        s = self.service(plan={"answer": "refuse", "text": "Not logged in"}, constants={"RECHECK_S": 0})
        self.partial(s)
        wait_for(s.notices)
        s.plan()
        self.assertEqual(s.post(FLAGGED)[1], "claude")
        s.plan(answer="refuse", text="Not logged in")
        self.partial(s)
        time.sleep(1.5)
        self.assertEqual(len(s.notices()), 1)

    def test_notices_name_a_missing_or_silent_claude(self):
        s = self.service(env={"OPEN_MIC_CLAUDE": "/nonexistent/claude"}, constants={"FOLDERS": []})
        self.partial(s)
        self.assertIn("not found", wait_for(s.notices)[0])
        s = self.service(plan={"answer": "hang"}, constants=HASTY)
        s.wait_until_ready()
        for _ in range(3):
            self.partial(s)
        self.assertIn("too slow", wait_for(s.notices)[0])

    def test_a_slow_or_broken_notifier_does_not_delay_the_answer(self):
        s = self.service(plan={"answer": "refuse", "text": "Overloaded"})
        with open(s.notifier, "w") as f:
            f.write("#!/bin/bash\nsleep 20\n")
        started = time.time()
        self.partial(s)
        self.assertLess(time.time() - started, 10)
        for notifier in ("off", "/nonexistent/notifier"):
            s = self.service(plan={"answer": "refuse", "text": "Overloaded"}, env={"OPEN_MIC_NOTIFIER": notifier})
            self.partial(s)
            self.partial(s)


class KeepingClaudeReady(ServiceTest):
    def test_the_pool_survives_a_missing_claude_and_prompt(self):
        s = self.service(env={"OPEN_MIC_CLAUDE": "/nonexistent/claude"},
                         constants={"FOLDERS": ["~/bin"], "CHECK_EVERY_S": 0.2, "BACK_OFF_S": 0.2})
        wait_for(lambda: s.log().count("missing (no such command") >= 3)
        prompt = os.path.join(s.dir, "cleanup-prompt.txt")
        os.rename(prompt, prompt + ".away")
        os.makedirs(os.path.join(s.home, "bin"))
        shutil.copy(os.path.join(FAKES, "claude"), os.path.join(s.home, "bin"))
        wait_for(lambda: "cleanup-prompt.txt" in s.log())
        self.assertEqual(s.started(), [])
        os.rename(prompt + ".away", prompt)
        s.wait_until_warm()  # nobody dictated, so this was the background check
        self.assertNotIn("Traceback", s.log())

    def test_a_missing_prompt_does_not_cost_the_ready_workers(self):
        s = self.service(constants={"CHECK_EVERY_S": 0.2})
        s.wait_until_warm()
        ready = s.started()
        os.remove(os.path.join(s.dir, "cleanup-prompt.txt"))
        time.sleep(1.5)
        self.assertEqual(s.post(FLAGGED)[1], "claude")
        self.assertIn(s.asked()[0], ready)

    def test_a_changed_prompt_is_used_by_the_next_dictation(self):
        s = self.service()
        s.wait_until_warm()
        old = s.started()
        path = os.path.join(s.dir, "cleanup-prompt.txt")
        os.utime(path, (1, 1))
        self.assertEqual(s.post(FLAGGED)[1], "claude")
        self.assertNotIn(s.asked()[0], old)

    def test_failed_starts_back_off(self):
        s = self.service(plan={"start": "exit", "text": "error: unknown option '--effort'"},
                         constants={"CHECK_EVERY_S": 0.1, "BACK_OFF_S": 1.5})
        wait_for(lambda: "unknown option" in s.log())
        time.sleep(4)
        self.assertLessEqual(len(s.started()), 5)  # one per check would be about 40
        self.assertGreater(len(s.started()), 2)
        s.plan()
        self.assertEqual(s.post(FLAGGED)[1], "claude")  # a dictation does not wait for the back-off
        s.wait_until_warm()

    def test_a_used_worker_is_replaced_right_after_its_answer(self):
        s = self.service()  # the check runs only every 25 s
        s.wait_until_warm()
        s.post(FLAGGED)
        used = s.asked()[0]
        wait_for(lambda: len(s.started()) == 3, seconds=15)
        wait_for(lambda: not alive(used), seconds=15)
        s.wait_until_warm()

    def test_idle_workers_are_refreshed_without_a_gap(self):
        s = self.service(constants={"CHECK_EVERY_S": 1, "REFRESH_AFTER_S": 2})
        s.wait_until_warm()

        def refreshed():
            started = s.started()  # it may be out of date by the next line
            self.assertTrue(any(map(alive, started)) or any(map(alive, s.started())))
            return len(started) >= 6 and not any(map(alive, started[:2]))
        wait_for(refreshed, seconds=60)

    def test_two_flagged_dictations_are_answered_side_by_side(self):
        s = self.service(plan={"delay": 4})
        s.wait_until_warm()
        started = time.time()
        with concurrent.futures.ThreadPoolExecutor() as threads:
            texts = ["This one was like slow.", "That one was like slow."]
            replies = list(threads.map(s.post, texts))
        self.assertLess(time.time() - started, 7.5)
        self.assertEqual([r[2] for r in replies], [f"<final>CLAUDE: {t}</final>" for t in texts])

    def test_many_dictations_during_refreshes_all_get_their_own_answer(self):
        s = self.service(constants={"CHECK_EVERY_S": 0.05, "REFRESH_AFTER_S": 0.1})
        texts = [f"Item {i} was like slow." for i in range(24)]
        with concurrent.futures.ThreadPoolExecutor(3) as threads:
            replies = list(threads.map(lambda t: s.post(t), texts))
        self.assertEqual(replies, [(200, "claude", f"<final>CLAUDE: {t}</final>") for t in texts])
        self.assertEqual(len(set(s.asked())), len(s.asked()))
        wait_for(lambda: sum(alive(p) for p in s.started()) <= 3)

    def test_stopping_the_service_ends_every_claude(self):
        s = self.service(plan={"answer": "hang"})
        s.wait_until_warm()
        waiting = threading.Thread(target=lambda: self.assertRaises(OSError, s.post, FLAGGED))
        waiting.start()
        wait_for(s.asked)
        s.proc.terminate()
        self.assertEqual(s.proc.wait(10), 0)
        waiting.join(20)
        self.assertFalse(waiting.is_alive())
        wait_for(lambda: not any(alive(p) for p in s.started()))
        self.assertNotIn("Traceback", s.log())


class TheServer(ServiceTest):
    def test_a_taken_port_is_reported_before_any_claude_starts(self):
        s = self.service()
        s.wait_until_warm()
        before = len(s.started())
        second = subprocess.run(["/usr/bin/python3", os.path.join(s.dir, "open-mic-server.py")],
                                env=s.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(second.returncode, 1)
        self.assertIn(f"cannot open port {s.port}", second.stderr)
        self.assertNotIn("listening", second.stderr)
        self.assertNotIn("Traceback", second.stderr)
        self.assertEqual(len(s.started()), before)

    def test_other_computers_cannot_reach_it(self):
        s = self.service()
        sockets = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-p", str(s.proc.pid), "-iTCP", "-sTCP:LISTEN", "-Fn"],
                                 capture_output=True, text=True).stdout
        self.assertEqual([line for line in sockets.splitlines() if line.startswith("n")], [f"n127.0.0.1:{s.port}"])

    def test_claude_gets_the_prompt_and_the_dictation_but_no_tools_or_settings(self):
        s = self.service()
        self.assertEqual(s.post(FLAGGED)[1], "claude")
        seen = s.seen()
        self.assertEqual(seen[0], [
            "-p", "--model", "haiku", "--effort", "low",
            "--system-prompt-file", os.path.join(s.dir, "cleanup-prompt.txt"),
            "--setting-sources", "", "--strict-mcp-config", "--tools", "",
            "--disable-slash-commands", "--no-session-persistence",
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"])
        self.assertIn({"type": "user", "message": {
            "role": "user", "content": f"<transcript>\n{FLAGGED}\n</transcript>"}}, seen)

    def test_no_token_means_no_service(self):
        s = self.service(files={"cleanup-token": "\n"}, wait=False)
        self.assertEqual(s.proc.wait(60), 1)
        self.assertIn("cleanup-token", s.log())

    def test_a_client_that_leaves_is_no_error(self):
        s = self.service(plan={"delay": 1})
        body = FLAGGED.encode()
        with socket.create_connection(("127.0.0.1", s.port)) as c:
            c.sendall(b"POST /clean HTTP/1.1\r\nauthorization: Bearer t0k3n\r\ncontent-length: %d\r\n\r\n" % len(body) + body)
            wait_for(s.asked)
            c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")
        wait_for(lambda: "left before" in s.log())
        self.assertNotIn("Traceback", s.log())
        self.assertEqual(s.post(RULED)[1], "rules")

    def test_the_log_has_dates_and_a_version_and_no_dictated_text(self):
        secret = "It was like Quixotry at 4417 Elm."
        s = self.codex_service(constants={"RECHECK_S": 0})
        for plan in ({}, {"answer": "refuse", "text": "limit for {text}"}, {"answer": "die", "text": "bad input: {text}"},
                     {"answer": "say", "text": "I heard {text}"}, {"answer": "refuse", "text": "cannot parse Quixotry"}):
            s.plan(**plan)
            s.plan("codex", **plan)
            s.post(secret)
        log = s.log()
        self.assertRegex(log.splitlines()[0], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d .*version \d")
        for line in log.splitlines():
            self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \S")
        for word in ("Quixotry", "4417", "Elm"):
            self.assertNotIn(word, log)
            self.assertNotIn(word, " ".join(s.notices()))

    def test_a_dictation_of_only_short_words_is_not_logged_either(self):
        text = "Is he ok or no? I am, no, we do it."
        s = self.service(plan={"answer": "die", "text": "cannot parse input: {text}"})
        self.partial(s, text)
        self.assertIn("Claude failed: exited", s.log())
        self.assertNotIn("he ok or no", s.log())

    def test_a_large_log_is_emptied(self):
        s = self.service(constants={"CHECK_EVERY_S": 0.3, "MAX_LOG_BYTES": 5000})
        with open(s.log_file(), "a") as f:
            f.write("old line\n" * 1000)
        wait_for(lambda: os.path.getsize(s.log_file()) < 5000)
        s.post(RULED)
        self.assertNotIn("\0", s.log())
        self.assertIn("rules only", s.log())


HEX = """#!/bin/bash
echo x >> "$(dirname "$0")/calls"
{ read -r code; cat; } < "$(dirname "$0")/reply"
exit "$code"
"""


class Vocabulary(ServiceTest):
    TEXT = "Ask Zorblax about the release."

    def with_hex(self, reply, code=0, **constants):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.folder = folder
        self.hex_says(reply, code)
        path = os.path.join(folder, "hex")
        with open(path, "w") as f:
            f.write(HEX)
        os.chmod(path, 0o755)
        return self.service(env={"OPEN_MIC_HEX": path}, constants=constants)

    def hex_says(self, reply, code=0):
        path = os.path.join(self.folder, "reply")
        with open(path + ".new", "w") as f:
            f.write(f"{code}\n{reply}")
        os.replace(path + ".new", path)  # a run of hex sees the old reply or the new one, never half

    def calls(self):
        try:
            return os.path.getsize(os.path.join(self.folder, "calls")) // 2
        except OSError:
            return 0

    def known(self, service):
        return service.post(self.TEXT)[1] == "rules"

    def test_a_failure_keeps_the_last_list_and_an_empty_list_clears_it(self):
        s = self.with_hex('{"entries": [{"term": "Zorblax"}]}', VOCABULARY_EVERY_S=0.3, VOCABULARY_RETRY_S=0.3)
        wait_for(lambda: self.known(s))
        for reply, code in (('{"status":"error","error":{"message":"Hex is not running"}}', 3), ('{"entries": []}', 1),
                            ('{"status":"error"}', 0), ("", 0), ("[]", 0), ('{"entries": null}', 0)):
            self.hex_says(reply, code)
            calls = self.calls()
            wait_for(lambda: self.calls() >= calls + 2)
            self.assertTrue(self.known(s), reply)
        self.assertIn("vocabulary not loaded: hex ended with exit code 3", s.log())
        self.hex_says('{"entries": []}')
        wait_for(lambda: not self.known(s))

    def test_one_bad_entry_is_skipped(self):
        s = self.with_hex('{"entries": [{"term": null}, {}, 7, "x", {"term": "Zorblax Corp"}]}')
        wait_for(lambda: self.known(s))

    def test_retries_wait_longer_each_time(self):
        s = self.with_hex("", 3, VOCABULARY_RETRY_S=0.5, VOCABULARY_EVERY_S=600)
        for seconds in (0.5, 1.0, 2.0):
            wait_for(lambda: f"Next try in {seconds} s" in s.log())
        self.hex_says('{"entries": [{"term": "Zorblax"}]}')
        wait_for(lambda: self.known(s))

    def test_a_new_known_word_works_without_a_restart(self):
        s = self.service(constants={"CHECK_EVERY_S": 0.3})
        text = "Ask Brelvik about the release."
        self.assertEqual(s.post(text)[1], "claude")
        with open(os.path.join(s.dir, "known-words.txt"), "a") as f:
            f.write("\nBrelvik\n")
        wait_for(lambda: s.post(text)[1] == "rules")


def load_service():
    """The service as a module, to put the pool into an exact state."""
    folder = os.path.join(ROOT, "src")
    before = dict(os.environ)
    os.environ.update(OPEN_MIC_DIR=folder, OPEN_MIC_NOTIFIER="off", OPEN_MIC_CLAUDE="/nonexistent/claude", OPEN_MIC_CODEX="off")
    try:
        spec = importlib.util.spec_from_file_location("open_mic_server", os.path.join(folder, "open-mic-server.py"))
        service = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(service)
    finally:
        os.environ.clear()
        os.environ.update(before)
    service.log = lambda *a: None
    return service


class CodexFolder(unittest.TestCase):
    """The settings folder that all Codex workers share."""

    def test_workers_that_start_at_the_same_time_never_see_half_written_settings(self):
        service = load_service()
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        seen, errors = set(), []
        for number in range(40):
            service.CODEX_DIR = os.path.join(folder, str(number))
            together = threading.Barrier(6)

            def start():
                together.wait(20)
                try:
                    service.CodexWorker.environment(None)
                    with open(os.path.join(service.CODEX_DIR, "config.toml")) as f:
                        seen.add(f.read())
                except OSError as e:
                    errors.append(e)
            threads = [threading.Thread(target=start) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
            self.assertEqual(sorted(os.listdir(service.CODEX_DIR)), ["auth.json", "config.toml"])
        self.assertEqual(errors, [])
        self.assertEqual(seen, {service.CODEX_SETTINGS})


class PoolRaces(unittest.TestCase):
    """A start that is still running while something else changes the pool."""

    def setUp(self):
        self.service = service = load_service()
        self.workers = workers = []
        self.may_start = threading.Event()
        self.may_start.set()
        self.is_starting = threading.Event()
        test = self

        class SlowWorker:
            def __init__(self, claude):
                test.is_starting.set()
                test.may_start.wait(20)
                self.stopped, self.old, self.said_ready = False, 0, test.starts_ready
                self.started = service.now()
                self.outcome = queue.Queue()
                workers.append(self)

            def alive(self):
                return not self.stopped

            def age(self):
                return self.old

            def usable(self):
                return self.alive() and self.old < service.MAX_AGE_S

            def warm(self):
                return self.said_ready or self.old > service.READY_AFTER_S

            def last_words(self):
                return "ended"

            def ask(self, text, deadline):
                if self.said_ready:
                    return "cleaned"
                test.while_not_ready()
                raise service.ModelError("starting")

            def stop(self, at_once=False):
                self.stopped = True

        self.starts_ready = True
        self.while_not_ready = lambda: None
        service.find_command = lambda saved: saved
        self.pool = service.Pool(SlowWorker, "claude", 2)
        self.pool.fill()
        self.is_starting.clear()

    def living(self):
        return [w for w in self.workers if not w.stopped]

    def during_a_refresh(self, action):
        """Run action() while the background check is starting a replacement."""
        old = self.pool.idle[0]
        old.old = self.service.REFRESH_AFTER_S + 1
        self.may_start.clear()
        check = threading.Thread(target=self.pool.check)
        check.start()
        self.assertTrue(self.is_starting.wait(20))
        result = action()
        self.may_start.set()
        check.join(20)
        self.assertFalse(check.is_alive())
        return old, result

    def test_a_checked_out_worker_is_not_stopped_by_the_refresh(self):
        old, worker = self.during_a_refresh(self.pool.check_out)
        self.assertIs(worker, old)
        self.assertFalse(old.stopped)
        self.pool.retire(worker)
        wait_for(lambda: old.stopped and len(self.living()) == 2)
        self.assertEqual(len(self.pool.idle), 2)
        self.assertEqual(self.pool.busy, set())

    def test_a_refresh_replaces_one_worker_and_keeps_the_other(self):
        old, _ = self.during_a_refresh(lambda: self.assertEqual(len(self.pool.idle), 2))
        wait_for(lambda: old.stopped)
        self.assertEqual(len(self.pool.idle), 2)
        self.assertEqual(len(self.living()), 2)

    def test_two_old_workers_are_replaced_in_two_checks(self):
        first, second = self.pool.idle
        first.old = second.old = self.service.REFRESH_AFTER_S + 1
        self.pool.check()
        self.assertEqual(self.pool.idle[0], second)  # warm, and next in line
        self.assertEqual(len(self.workers), 3)
        self.pool.check()
        self.assertNotIn(second, self.pool.idle)
        self.assertEqual((len(self.pool.idle), len(self.workers)), (2, 4))

    def test_the_second_is_replaced_only_when_the_first_new_one_is_ready(self):
        first, second = self.pool.idle
        first.old = second.old = self.service.REFRESH_AFTER_S + 1
        self.starts_ready = False
        for _ in range(3):  # as on a Mac so busy that a start takes longer than the time between two checks
            self.pool.check()
        self.assertTrue(first.stopped or wait_for(lambda: first.stopped))
        self.assertIn(second, self.pool.idle)
        self.assertEqual(len(self.workers), 3)
        self.workers[-1].said_ready = True
        self.pool.check()
        self.assertNotIn(second, self.pool.idle)

    def test_nothing_is_replaced_while_another_one_starts(self):
        old = self.pool.idle[0]
        old.old = self.service.REFRESH_AFTER_S + 1
        self.pool.retire(self.pool.idle.pop())
        wait_for(lambda: len(self.pool.idle) == 2)
        self.pool.idle.pop()
        self.pool.starting = 1
        self.pool.check()
        self.assertEqual(self.pool.idle, [old])

    def test_a_dictation_during_a_refresh_leaves_a_ready_worker(self):
        self.starts_ready = False
        ready = self.pool.idle[1]
        old, worker = self.during_a_refresh(lambda: self.pool.idle.pop(1))  # the dictation gets the ready one
        self.assertIs(worker, ready)
        self.assertIn(old, self.pool.idle)
        self.assertFalse(old.stopped)
        self.assertTrue(self.pool.warm())
        self.pool.fill()
        self.assertEqual(len(self.pool.idle), 2)
        self.workers[-1].said_ready = True
        self.pool.check()  # the refresh is made up for as soon as the new one is ready
        self.assertNotIn(old, self.pool.idle)

    def test_a_refresh_that_comes_too_late_leaves_no_third_worker(self):
        self.starts_ready = False
        old, _ = self.during_a_refresh(lambda: setattr(self.pool.idle[1], "said_ready", False))
        self.assertIn(old, self.pool.idle)
        self.assertEqual(len(self.pool.idle), 2)
        wait_for(lambda: len(self.living()) == 2)

    def test_workers_that_expire_during_a_refresh_do_not_push_out_the_new_one(self):
        def expire():
            for worker in self.pool.idle:
                worker.old = self.service.MAX_AGE_S + 1
        old, _ = self.during_a_refresh(expire)
        self.assertEqual(self.pool.idle, [self.workers[-1]])
        self.pool.fill()  # the expired ones no longer take up its places
        self.assertEqual(self.pool.idle, self.workers[-2:])
        wait_for(lambda: self.living() == self.workers[-2:])

    def test_a_new_ready_worker_is_kept_and_a_cold_one_goes(self):
        first, second = self.pool.check_out(), self.pool.check_out()
        first.said_ready = second.said_ready = False
        self.may_start.clear()
        self.pool._give_back(first)  # starts a third one, because the second is still busy
        self.assertTrue(self.is_starting.wait(20))
        self.pool._give_back(second)
        self.may_start.set()
        wait_for(lambda: len(self.workers) == 3 and not self.pool.starting)
        self.assertEqual(len(self.pool.idle), 2)
        self.assertIs(self.pool.check_out(), self.workers[2])
        wait_for(lambda: len(self.living()) == 2)

    def test_a_worker_that_comes_back_during_a_start_leaves_no_third_one(self):
        first, second = self.pool.check_out(), self.pool.check_out()
        self.pool.retire(first)
        wait_for(self.is_starting.is_set)
        wait_for(lambda: len(self.pool.idle) == 2)
        self.pool.idle.pop().stop()
        self.is_starting.clear()
        self.may_start.clear()
        fill = threading.Thread(target=self.pool.fill)
        fill.start()
        self.assertTrue(self.is_starting.wait(20))
        self.pool._give_back(second)
        self.may_start.set()
        fill.join(20)
        self.assertEqual(len(self.pool.idle), 2)
        wait_for(lambda: len(self.living()) == 2)

    def test_a_worker_that_starts_during_shutdown_is_stopped(self):
        self.during_a_refresh(self.pool.close)
        wait_for(lambda: not self.living())
        with self.assertRaises(self.service.ModelError):
            self.pool.check_out()
        self.assertEqual(self.living(), [])

    def test_a_failed_refresh_keeps_the_old_worker(self):
        old = self.pool.idle[0]
        old.old = self.service.REFRESH_AFTER_S + 1

        def fail(claude):
            raise FileNotFoundError(2, "No such file or directory")
        self.pool.worker = fail
        self.pool.check()
        self.assertIn(old, self.pool.idle)
        self.assertFalse(old.stopped)
        self.assertIs(self.pool.check_out(), old)

    def test_after_sleep_old_workers_are_not_used(self):
        for worker in self.pool.idle:
            worker.old = self.service.MAX_AGE_S + 1
        old = list(self.pool.idle)
        self.assertNotIn(self.pool.check_out(), old)
        wait_for(lambda: all(w.stopped for w in old))

    def clean(self):
        return self.pool.clean(FLAGGED, 0, lambda answer: answer)

    def test_a_start_that_hangs_does_not_keep_a_ready_worker_waiting(self):
        self.pool.idle[0].said_ready = False
        for _ in range(3):
            self.assertEqual(self.clean(), "cleaned")
            wait_for(lambda: len(self.pool.idle) == 2)

    def test_a_start_that_hangs_does_not_replace_a_ready_worker(self):
        first, second = self.pool.idle
        first.said_ready = second.said_ready = False

        def others_get_ready():
            self.pool.fill()
            second.said_ready = True
        self.while_not_ready = others_get_ready
        self.assertRaises(self.service.ModelError, self.clean)
        self.assertEqual([w.said_ready for w in self.pool.idle], [True, True])

    def test_many_dictations_during_a_cold_start_leave_two_workers(self):
        self.starts_ready = False
        for worker in self.pool.idle:
            worker.said_ready = False
        together = threading.Barrier(5)  # all five are waiting before the first one gives up
        self.while_not_ready = lambda: together.wait(20)
        with concurrent.futures.ThreadPoolExecutor(5) as threads:
            for _ in range(5):
                threads.submit(self.clean)
        wait_for(lambda: len(self.living()) == 2)
        self.assertEqual(sorted(map(id, self.pool.idle)), sorted(map(id, self.living())))


class Memory(unittest.TestCase):
    """What the service remembers about failures, with the values a user gets and a clock that the test
    moves. Everything runs in one thread. A dictation takes no time unless a model lets it run out."""

    def setUp(self):
        self.service = service = load_service()
        self.time = 1000.0
        self.signed_in_at = 0
        self.plan = {"claude": "ok", "codex": "ok"}  # `ok`, or the kind of the failure
        self.asked = []
        test = self

        class StandIn:
            def __init__(self, path):
                self.name, self.started, self.outcome, self.said_ready = path, test.time, queue.Queue(), True

            def alive(self):
                return True

            def age(self):
                return test.time - self.started

            def usable(self):
                return self.age() < service.MAX_AGE_S

            def warm(self):
                return True

            def ask(self, text, deadline):
                test.asked.append(self.name)
                plan = test.plan[self.name]
                if plan == "timeout":
                    test.time = deadline
                if plan == "signed-out" and self.started > test.signed_in_at:
                    plan = "ok"
                if plan != "ok":
                    raise service.ModelError(plan)
                return f"<final>{text}</final>"

            def stop(self, at_once=False):
                pass

        service.now = lambda: self.time
        service.in_background = lambda function, *args: function(*args)
        service.find_command = lambda saved: saved
        self.stand_in = StandIn
        self.models("claude", "codex")

    def models(self, *names):
        made = [self.service.Model(name.title(), self.stand_in, name, 2) for name in names]
        self.service.MODELS = made
        self.service.CLAUDE, self.service.CODEX = (made + [None])[:2]
        self.checked = 0

    def dictate(self, at, text=FLAGGED):
        """(source, the models that were asked) for a dictation `at` seconds after the start."""
        while 1000 + self.checked <= 1000 + at:  # the background check, which also fills the pools
            self.time = max(self.time, 1000.0 + self.checked)
            for model in self.service.MODELS:
                model.pool.check()
            self.checked += self.service.CHECK_EVERY_S
        self.time = max(self.time, 1000.0 + at)
        self.asked = []
        return self.service.clean(text, self.time)[0], self.asked

    def test_an_outage_is_tried_less_and_less_often_but_at_least_once_a_minute(self):
        self.models("claude")
        self.plan["claude"] = "refused"
        tried = [at for at in range(260) if self.dictate(at)[1]]
        self.assertEqual(tried, [0, 1, 6, 16, 36, 76, 136, 196, 256])
        self.plan["claude"] = "ok"
        self.assertEqual(self.dictate(316)[0], "claude")
        self.plan["claude"] = "refused"
        self.assertEqual([at for at in range(317, 325) if self.dictate(at)[1]], [317, 318, 323])  # as new

    def test_cleanup_is_back_seconds_after_a_short_network_gap(self):
        self.plan = {"claude": "timeout", "codex": "timeout"}
        for at in (0, 4, 7):
            self.assertEqual(self.dictate(at)[0], "partial")
        self.plan = {"claude": "ok", "codex": "ok"}
        self.assertEqual(self.dictate(15)[0], "claude")

    def test_a_usage_limit_is_tried_once_a_minute(self):
        self.plan["claude"] = "limit"
        tried = [at for at in range(0, 130, 5) if "claude" in self.dictate(at)[1]]
        self.assertEqual(tried, [0, 60, 120])

    def test_a_long_dictation_that_ran_out_of_time_says_nothing_about_the_next_one(self):
        self.plan = {"claude": "timeout", "codex": "timeout"}
        for at in (0, 5, 10, 15):
            self.assertEqual(self.dictate(at, FLAGGED + " It works." * 100)[0], "partial")
        self.plan = {"claude": "ok", "codex": "ok"}
        self.assertEqual(self.dictate(20), ("claude", ["claude", "codex"]))
        self.assertEqual(self.dictate(25), ("claude", ["claude"]))

    def test_an_outage_does_not_make_every_long_dictation_wait(self):
        self.models("claude")
        self.plan["claude"] = "timeout"
        long = FLAGGED + " It works." * 21
        self.assertEqual([at for at in range(0, 60, 3) if self.dictate(at, long)[1]], [0, 3, 12, 24, 48])
        self.assertEqual(self.dictate(60)[1], ["claude"])  # a short one still gets its try
        self.plan["claude"] = "ok"
        self.assertEqual(self.dictate(63)[0], "claude")
        self.assertEqual(self.dictate(64, long)[0], "claude")  # and its answer ends the pause for long ones

    def test_codex_is_asked_too_after_claude_was_late_for_a_long_dictation(self):
        for at in (0, 10, 20):
            self.plan["claude"] = "timeout"
            self.assertEqual(self.dictate(at, FLAGGED + " It works." * 60)[0], "codex" if at else "partial")
            self.plan["claude"] = "ok"
            self.assertEqual(self.dictate(at + 5)[0], "claude")

    def test_a_slow_start_never_stops_the_next_dictation_from_asking(self):
        self.models("claude")
        self.plan["claude"] = "starting"
        self.assertEqual([self.dictate(at) for at in range(0, 10, 2)], [("partial", ["claude"])] * 5)
        self.plan["claude"] = "ok"
        self.assertEqual(self.dictate(10)[0], "claude")

    def test_the_person_hears_of_a_second_usage_limit(self):
        said = []
        self.service.notify = said.append
        for at in (0, 1200):
            self.plan["claude"] = "limit"
            self.assertEqual([self.dictate(at + more)[0] for more in (0, 5)], ["codex"] * 2)
            self.plan["claude"] = "ok"
            self.assertEqual(self.dictate(at + 100)[0], "claude")
        self.assertEqual(said, [
            "The Claude usage limit is reached. Codex cleans up your dictations until that is fixed."] * 2)

    def test_a_late_answer_is_remembered_for_some_minutes(self):
        self.plan["claude"] = "timeout"
        self.dictate(0)
        self.plan["claude"] = "ok"
        self.assertEqual(self.dictate(5), ("claude", ["claude", "codex"]))
        self.assertEqual(self.dictate(120), ("claude", ["claude", "codex"]))
        self.assertEqual(self.dictate(600), ("claude", ["claude"]))

    def test_after_a_sign_in_the_next_try_is_made_by_a_worker_that_knows_it(self):
        self.models("claude")
        self.plan["claude"] = "signed-out"
        self.signed_in_at = 1003
        self.assertEqual([self.dictate(at)[0] for at in range(0, 60, 6)], ["partial"] * 10)
        self.assertEqual(self.dictate(60)[0], "claude")

    def test_a_sign_in_long_after_the_failure_costs_one_more_dictation(self):
        self.models("claude")
        self.plan["claude"] = "signed-out"
        self.dictate(0)
        self.signed_in_at = 1300
        self.assertEqual([self.dictate(at)[0] for at in (400, 405)], ["partial", "claude"])


class Messages(unittest.TestCase):
    def test_what_a_message_from_a_model_means(self):
        kind = load_service().error_kind
        for message, meaning in (
                ("Your organization is out of usage credits. Contact your admin to add more.", "limit"),
                ("Your org is out of usage", "limit"),
                ("You've reached your Fable limit for this week", "limit"),
                ("API Error: Server is temporarily limiting requests (not your usage limit) · Rate limited", "refused"),
                ("Overloaded", "refused")):
            self.assertEqual(kind(message, "refused"), meaning, message)


    def test_keys_in_a_message_are_hidden(self):
        clean = load_service().without_dictation
        for key in ("sk-ant-api03-Ab12Cd34Ef56Gh78", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0"):
            message = clean(f"Invalid API key: {key}\nCheck your settings", "Call Jo tomorrow")
            self.assertEqual(message.replace(".(hidden)", ""), "Invalid API key: (hidden) Check your settings")
        self.assertEqual(clean("Authorization: Bearer abcdefghijklmnop", "Call Jo"), "Authorization: (hidden)")
        self.assertEqual(clean("proxy http://jo:Passw0rd@proxy.example:8080", "Call Ann"), "proxy http://(hidden)@proxy.example:8080")
        for plain in ("exit code 1: cannot open /usr/local/lib/node_modules/something",
                      "error: unknown option '--disable-slash-commands'", "model: claude-opus-4-5-20251101 not found",
                      "UNABLE_TO_GET_ISSUER_CERT_LOCALLY", "Missing bearer or basic authentication in header"):
            self.assertEqual(clean(plain, "Send it to Ben"), plain)
        # Words that a cut command may drop are still words of the dictation.
        self.assertNotIn("wrong", clean("error near: wrong number", "The wrong one"))


class Clock(unittest.TestCase):
    def test_it_counts_the_time_that_the_mac_slept(self):
        service, real = load_service(), time.clock_gettime
        before = service.now()
        with mock.patch.object(time, "clock_gettime", lambda c: real(c) + (7200 if c == time.CLOCK_MONOTONIC else 0)):
            self.assertGreaterEqual(service.now() - before, 7200)  # a worker from before is too old now


if __name__ == "__main__":
    unittest.main()
