"""install.sh and uninstall.sh, run in a temporary home folder with stand-in
launchctl, hex, claude and codex commands. The full installs start the real service on a
free port. Nothing here may reach the real ~/.config/hex, Hex, launchd or port
47821: check_isolation runs before every script and stops the test otherwise.

Run from the repository root: python3 -m unittest discover -s tests
"""
import hashlib
import json
import os
import plistlib
import shutil
import signal
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
FAKES = os.path.join(ROOT, "tests", "fakes")
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
LIVE_PORT = "47821"
OWN_CONFIG = "// my own transforms\nexport default { transformations: { sig: {} } }\n"
MARKER = "// Written by Open Mic, from an older install\n"
INSTALLED = ("cleanup_rules.py", "cleanup-prompt.txt", "open-mic-server.py", "base-words.txt",
             "cleanup-token", ".open-mic-config.sha256")

# A service that starts but is not Open Mic: it answers with other text, then not at all.
WRONG_SERVICE = '''
import os, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Handler(BaseHTTPRequestHandler):
    seen = 0
    def do_POST(self):
        Handler.seen += 1
        if Handler.seen > 3:
            time.sleep(300)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"<final>hi</final>")
ThreadingHTTPServer(("127.0.0.1", int(os.environ["OPEN_MIC_PORT"])), Handler).serve_forever()
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Sandbox(unittest.TestCase):
    """A temporary home folder and a copy of the repository to install from. The
    copy's rules tests are empty, because test_cleanup_rules.py already runs them."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="open mic home ")  # a space, like many real paths
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.repo = os.path.join(self.home, "open mic repo")
        for folder in ("src", "templates"):
            shutil.copytree(os.path.join(ROOT, folder), os.path.join(self.repo, folder))
        for script in ("install.sh", "uninstall.sh"):
            shutil.copy(os.path.join(ROOT, script), self.repo)
        self.write(os.path.join(self.repo, "tests", "test_cleanup_rules.py"), "")
        self.dir = os.path.join(self.home, ".config", "hex")
        self.plist = os.path.join(self.home, "Library", "LaunchAgents", "com.openmic.cleanup.plist")
        self.log = os.path.join(self.home, "Library", "Logs", "open-mic.log")
        self.jobs = os.path.join(self.home, "launchctl state")
        self.state = os.path.join(self.home, "hex-state.json")
        self.set_hex(["lowercase"])
        self.port = free_port()
        # Built from nothing, so no setting of the person running the tests leaks in.
        self.env = {"HOME": self.home, "USER": "tester", "TMPDIR": tempfile.gettempdir(),
                    "PATH": FAKES + ":" + SYSTEM_PATH, "OPEN_MIC_PORT": str(self.port),
                    "OPEN_MIC_CLAUDE": os.path.join(FAKES, "claude"), "FAKE_HEX_STATE": self.state,
                    "FAKE_LAUNCHCTL_DIR": self.jobs}
        self.addCleanup(self.stop_service)

    def stop_service(self):
        try:
            with open(os.path.join(self.jobs, "loaded")) as f:
                os.killpg(int(f.read()), signal.SIGKILL)
        except (OSError, ValueError):
            pass

    def check_isolation(self, env):
        """Stop here, before the script runs, if anything could reach the live install."""
        for command in ("launchctl", "hex", "claude", "codex"):
            found = subprocess.run(["/bin/bash", "-c", 'type -P "$0"', command], env=env,
                                   capture_output=True, text=True).stdout.strip()
            self.assertEqual(found, os.path.join(FAKES, command), "the stand-in is not first on PATH")
        self.assertNotEqual(env["HOME"], os.path.expanduser("~"))
        self.assertEqual(env["HOME"], self.home)
        self.assertIn(os.path.realpath(tempfile.gettempdir()), os.path.realpath(self.home))
        port = env.get("OPEN_MIC_PORT") or self.plist_port()
        self.assertTrue(port, "the installer would use the live port")
        self.assertNotEqual(port, LIVE_PORT)
        for name in ("OPEN_MIC_CLAUDE", "OPEN_MIC_CODEX"):
            path = env.get(name) or self.job_settings().get(name) or FAKES
            self.assertTrue(path.startswith((FAKES, self.home)) or not path.startswith("/"), path)

    def job_settings(self):
        if not os.path.exists(self.plist):
            return {}
        with open(self.plist, "rb") as f:
            return plistlib.load(f)["EnvironmentVariables"]

    def plist_port(self):
        return self.job_settings().get("OPEN_MIC_PORT")

    def run_script(self, script, *args, **env):
        """Run a script. Keyword arguments change its environment; None removes a name."""
        return self.run_command([os.path.join(self.repo, script), *args], **env)

    def run_command(self, command, **env):
        env = {k: v for k, v in dict(self.env, **env).items() if v is not None}
        self.check_isolation(env)
        # A session of its own, so that ctrl_c_at reaches the script and not the tests. Tests that
        # run in the background ignore Ctrl-C, and a script would inherit that.
        return subprocess.run(command, env=env, cwd=self.home, start_new_session=True,
                              preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)

    def run_printed(self, output, before, **env):
        """Run the command that the output shows after `before`, as pasted into a terminal."""
        self.assertIn(before, output)
        return self.run_command(["/bin/zsh", "-fc", output.split(before, 1)[1].splitlines()[0]], **env)

    def ctrl_c_at(self, command):
        """A PATH on which this system command first presses Ctrl-C, so a script can be
        interrupted at an exact point."""
        folder = os.path.join(self.home, "ctrl-c")
        self.write(os.path.join(folder, command),
                   f'#!/bin/bash\nkill -INT 0\nsleep 0.2\nexec /usr/bin/{command} "$@"\n', 0o755)
        return f"{FAKES}:{folder}:{SYSTEM_PATH}"

    def install(self, *args, **env):
        r = self.run_script("install.sh", *args, **env)
        log = self.read(self.log) if os.path.exists(self.log) else ""
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + log)
        return r

    def set_hex(self, transformations, modes=()):
        self.write(self.state, json.dumps({"name": "Global", "transformations": transformations}))
        self.write(self.state + ".modes", json.dumps(
            [{"name": n, "applications": [n], "transformations": t} for n, t in modes]))

    def hex(self):
        """What Hex has selected: the default mode's list, then each mode's."""
        modes = json.loads(self.read(self.state + ".modes"))
        return (json.loads(self.read(self.state))["transformations"],
                {m["name"]: m["transformations"] for m in modes})

    def hex_changes(self):
        return [l for l in self.calls(self.state + ".calls") if l.startswith("settings set")]

    def launchctl_calls(self):
        return [l.split()[0] for l in self.calls(os.path.join(self.jobs, "calls"))]

    def calls(self, path):
        return self.read(path).splitlines() if os.path.exists(path) else []

    def switch(self, name, number):
        self.write(os.path.join(self.jobs, name), str(number))

    def read(self, name):
        with open(os.path.join(self.dir, name)) as f:
            return f.read()

    def write(self, name, text, mode=None):
        path = os.path.join(self.dir, name) if hasattr(self, "dir") else name
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        if mode:
            os.chmod(path, mode)
        return path

    def files(self, start=""):
        return sorted(f for f in os.listdir(self.dir) if f.startswith(start)) \
            if os.path.isdir(self.dir) else []

    def is_private(self, name):
        return stat.S_IMODE(os.stat(os.path.join(self.dir, name)).st_mode) & 0o077 == 0

    def source(self, text):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/clean", data=text.encode(),
            headers={"authorization": "Bearer " + self.read("cleanup-token").strip()})
        with urllib.request.urlopen(request, timeout=30) as reply:
            return reply.headers["x-open-mic-source"]

    def post(self, text, port=None):
        request = urllib.request.Request(
            f"http://127.0.0.1:{port or self.port}/clean", data=text.encode(),
            headers={"authorization": "Bearer " + self.read("cleanup-token").strip()})
        with urllib.request.urlopen(request, timeout=30) as reply:
            return reply.read().decode()

    def wait_for_answer(self, text, expected):
        """Post until this answer comes. On a busy Mac a stand-in can miss the time limit."""
        deadline = time.time() + 90
        while (answer := self.post(text)) != expected and time.time() < deadline:
            time.sleep(1)
        self.assertEqual(answer, expected)

    def answers(self, port):
        with socket.socket() as s:
            s.settimeout(2)
            return s.connect_ex(("127.0.0.1", port)) == 0

    def wait_for_port(self, open=True):
        deadline = time.time() + 60
        while self.answers(self.port) != open and time.time() < deadline:
            time.sleep(0.5)

    def assertNothingInstalled(self):
        self.assertFalse(os.path.exists(self.plist))
        self.assertFalse(os.path.exists(os.path.join(self.jobs, "loaded")))
        self.assertEqual(self.hex_changes(), [])


class Isolation(Sandbox):
    def test_a_script_that_could_reach_the_live_install_is_never_started(self):
        self.write(os.path.join(self.repo, "install.sh"), f"#!/bin/bash\ntouch '{self.home}/started'\n", 0o755)
        for unsafe in ({"PATH": SYSTEM_PATH}, {"PATH": SYSTEM_PATH + ":" + FAKES},
                       {"OPEN_MIC_PORT": None}, {"OPEN_MIC_PORT": LIVE_PORT},
                       {"HOME": os.path.expanduser("~")}):
            with self.subTest(unsafe):
                with self.assertRaises(AssertionError):
                    self.run_script("install.sh", **unsafe)
                self.assertFalse(os.path.exists(os.path.join(self.home, "started")))


class FilesOnly(Sandbox):
    """install.sh --no-service."""

    def test_install_writes_a_working_private_config(self):
        self.install("--no-service")
        for f in INSTALLED + ("known-words.txt",):
            self.assertIn(f, self.files())
        config = self.read("hex.config.ts")
        token = self.read("cleanup-token").strip()
        self.assertNotRegex(config, r"__[A-Z_]+__")  # every placeholder filled
        self.assertIn(f'const TOKEN = "{token}"', config)
        self.assertIn(f"http://127.0.0.1:{self.port}/clean", config)
        self.assertIn(os.path.join(self.dir, "cleanup_rules.py"), config)
        self.assertEqual(len(token), 32)
        self.assertEqual(self.read(".open-mic-config.sha256").strip(),
                         hashlib.sha256(config.encode()).hexdigest())
        for secret in ("cleanup-token", "hex.config.ts"):  # only the user can read the token
            self.assertTrue(self.is_private(secret), secret)
        self.assertNothingInstalled()
        self.assertEqual(self.launchctl_calls(), [])

    def test_install_keeps_the_users_own_files(self):
        self.write("hex.config.ts", "// my own transforms\n")
        self.write("known-words.txt", "kubernetes\n")
        self.write("base-words.txt", "outdated\n")
        self.install("--no-service")
        backups = self.files("hex.config.ts.before-open-mic")
        self.assertEqual(len(backups), 1)
        self.assertEqual(self.read(backups[0]), "// my own transforms\n")
        self.assertEqual(self.read("known-words.txt"), "kubernetes\n")
        # Open Mic's own list is replaced by every install, so new words arrive.
        self.assertEqual(self.read("base-words.txt"),
                         self.read(os.path.join(self.repo, "src", "base-words.txt")))

    def test_token_stays_private_when_a_readable_config_existed(self):
        self.write("hex.config.ts", MARKER, 0o644)
        self.install("--no-service")
        for f in self.files("hex.config.ts"):  # the new config, and the copy of the old one
            self.assertTrue(self.is_private(f), f)

    def test_any_folder_name_is_written_exactly(self):
        # __PORT__ in the name must not be taken for a placeholder.
        odd = os.path.join(self.home, 'a & b | "c" \\ d __PORT__')
        self.install("--no-service", OPEN_MIC_DIR=odd)
        with open(os.path.join(odd, "hex.config.ts")) as f:
            line = next(l for l in f if l.startswith("const RULES_FILE = "))
        self.assertEqual(json.loads(line[len("const RULES_FILE = "):]),
                         os.path.join(odd, "cleanup_rules.py"))

    def test_relative_paths_are_made_absolute(self):
        r = self.install("--no-service", OPEN_MIC_DIR="rel/dir")
        self.assertNotIn("approve", r.stdout)  # Hex never reads a config from there
        with open(os.path.join(self.home, "rel", "dir", "hex.config.ts")) as f:
            config = f.read()
        here = os.path.realpath(self.home)
        self.assertIn(json.dumps(os.path.join(here, "rel/dir/cleanup_rules.py")), config)

    def test_reinstall_keeps_the_token_and_makes_no_new_backup(self):
        self.install("--no-service")
        token = self.read("cleanup-token")
        self.install("--no-service")
        self.assertEqual(self.read("cleanup-token"), token)
        self.assertEqual(self.files("hex.config"), ["hex.config.ts"])

    def test_works_while_hex_is_closed(self):
        self.install("--no-service", FAKE_HEX_CLOSED="1")
        self.assertIn("hex.config.ts", self.files())

    def test_bad_values_are_refused_before_any_change(self):
        not_a_program = self.write(os.path.join(self.home, "notes.txt"), "")
        cases = [{"OPEN_MIC_PORT": p} for p in ("0", "080", "08080", "1023", "65536", "99999", "1e4")] + [
            {name: c} for name in ("OPEN_MIC_CLAUDE", "OPEN_MIC_CODEX") for c in (self.home, not_a_program)]
        for case in cases:
            with self.subTest(case):
                r = self.run_script("install.sh", "--no-service", **case)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(list(case)[0], r.stderr)
                self.assertEqual(self.files(), [])


class Arguments(Sandbox):
    def test_help_changes_nothing(self):
        for script in ("install.sh", "uninstall.sh"):
            for flag in ("-h", "--help"):
                with self.subTest(script=script, flag=flag):
                    r = self.run_script(script, flag)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertIn("./" + script, r.stdout)
                    self.assertEqual((self.files(), self.launchctl_calls()), ([], []))

    def test_anything_unknown_is_an_error(self):
        for args in (["install.sh", "--no-services"], ["install.sh", "-v", "--no-service"],
                     ["install.sh", "--no-service", "extra"], ["uninstall.sh", "--force"]):
            with self.subTest(args):
                r = self.run_script(*args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("Unknown", r.stderr)
                self.assertEqual((self.files(), self.launchctl_calls()), ([], []))

    def test_another_folder_needs_no_service(self):
        r = self.run_script("install.sh", OPEN_MIC_DIR=os.path.join(self.home, "elsewhere"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("--no-service", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.home, "elsewhere")))
        self.assertNothingInstalled()


class FullInstall(Sandbox):
    def test_a_new_install_works_from_start_to_finish(self):
        self.set_hex(["lowercase", "no-trailing-punctuation"],
                     [("Slack", ["lowercase"]), ("Terminal", []), ("Mail", ["open-mic"])])
        r = self.install()
        # The service answers both paths.
        self.assertEqual(self.post("Um, can you check the the logs please?"),
                         "<final>Can you check the logs please?</final>")
        self.wait_for_answer("It was like really slow.", "<final>CLAUDE: It was like really slow.</final>")
        self.assertNotIn("Warning", r.stdout + r.stderr)
        # Open Mic runs first, so the user's own steps have the last word. Modes are left alone.
        self.assertEqual(self.hex(), (["open-mic", "lowercase", "no-trailing-punctuation"],
                                      {"Slack": ["lowercase"], "Terminal": [], "Mail": ["open-mic"]}))
        modes_line = next(l for l in r.stdout.splitlines() if "Slack" in l)
        self.assertIn("Terminal", modes_line)
        self.assertNotIn("Mail", modes_line)
        # How to test it, then the approval step.
        self.assertIn(str(self.port), r.stdout)
        self.assertLess(r.stdout.index("Um, can you check the the logs please?"),
                        r.stdout.index("It was like really slow."))
        self.assertLess(r.stdout.index("It was like really slow."), r.stdout.index("approve"))
        # The job, as launchd reads it.
        with open(self.plist, "rb") as f:
            job = plistlib.load(f)
        self.assertEqual((job["ProcessType"], job["ThrottleInterval"]), ("Interactive", 10))
        self.assertEqual((job["RunAtLoad"], job["KeepAlive"]), (True, True))  # after a login and after a crash
        self.assertEqual(job["EnvironmentVariables"], {
            "OPEN_MIC_DIR": self.dir, "OPEN_MIC_PORT": str(self.port),
            "OPEN_MIC_CLAUDE": os.path.join(FAKES, "claude"),
            "OPEN_MIC_CODEX": os.path.join(FAKES, "codex"),
            "OPEN_MIC_HEX": os.path.join(FAKES, "hex"), "OPEN_MIC_PATH": ""})
        self.assertIn("Claude answered.", r.stdout)
        self.assertIn("go to OpenAI", r.stdout)
        self.assertIn("no started Claude is ready", r.stdout)
        self.assertNotIn("can undo them", r.stdout)
        # A word added to known-words.txt works without a restart.
        self.wait_for_answer("Ask Brelvik about it.", "<final>CLAUDE: Ask Brelvik about it.</final>")
        with open(os.path.join(self.dir, "known-words.txt"), "a") as f:
            f.write("brelvik\n")
        deadline = time.time() + 90
        while self.source("Ask Brelvik about it.") != "rules" and time.time() < deadline:
            time.sleep(2)
        self.assertEqual(self.source("Ask Brelvik about it."), "rules")

    def test_reinstall_changes_only_what_it_must(self):
        self.install()
        self.set_hex(["lowercase", "open-mic"])  # an order the user chose
        before = os.stat(os.path.join(self.dir, "hex.config.ts")).st_mtime_ns
        changes = len(self.hex_changes())
        # launchd takes a moment to let go of the old job, and may refuse the new one at first.
        self.switch("linger", 3)
        self.switch("fail-bootstrap", 2)
        r = self.install(OPEN_MIC_PORT=None)  # the port comes from the installed job
        self.assertEqual(self.plist_port(), str(self.port))
        self.assertEqual(self.post("Hello there."), "<final>Hello there.</final>")
        self.assertEqual(os.stat(os.path.join(self.dir, "hex.config.ts")).st_mtime_ns, before)
        self.assertNotIn("approve", r.stdout)
        self.assertEqual(self.hex()[0], ["lowercase", "open-mic"])
        self.assertEqual(len(self.hex_changes()), changes)
        # The order stays, but Open Mic undoes "lowercase" there, so the person hears about it.
        note = next(l for l in r.stdout.splitlines() if "can undo them: lowercase." in l)
        self.assertIn("turn Open Mic cleanup off", note)
        self.install("--no-service", OPEN_MIC_PORT=None)
        self.assertIn(f":{self.port}/clean", self.read("hex.config.ts"))

    def test_the_approval_step_is_shown_until_an_install_is_complete(self):
        self.set_hex(["open-mic"])
        self.assertIn("approve the Open Mic config", self.install("--no-service").stdout)
        # The config is already in place now. Ctrl-C while a model is asked:
        r = self.run_script("install.sh", PATH=self.ctrl_c_at("tr"))
        self.assertEqual(r.returncode, 130)
        self.assertIn("approve the Open Mic config", r.stderr)
        self.assertIn("approve the Open Mic config", self.install().stdout)
        self.assertNotIn("approve", self.install().stdout)
        # Hex asks again once Open Mic was off, although the config is the same.
        self.set_hex(["lowercase"])
        self.assertIn("approve the Open Mic config", self.install().stdout)

    def test_an_update_keeps_the_chosen_commands_while_they_exist(self):
        tools = os.path.join(self.home, "my tools")
        chosen = {}
        for name in ("claude", "codex"):
            chosen[name] = self.write(os.path.join(tools, name),
                                      f'#!/bin/bash\nexec "{FAKES}/{name}" "$@"\n', 0o755)
        node = self.write(os.path.join(tools, "node"), "#!/bin/bash\n", 0o755)
        self.install(OPEN_MIC_CLAUDE=chosen["claude"], OPEN_MIC_CODEX=chosen["codex"],
                     PATH=f"{FAKES}:{tools}:{SYSTEM_PATH}")
        r = self.install(OPEN_MIC_CLAUDE=None)  # others are on PATH, and node no longer is
        settings = self.job_settings()
        self.assertEqual((settings["OPEN_MIC_CLAUDE"], settings["OPEN_MIC_CODEX"], settings["OPEN_MIC_PATH"]),
                         (chosen["claude"], chosen["codex"], os.path.dirname(node)))
        self.assertIn(f"claude is {chosen['claude']}, codex is {chosen['codex']}", r.stdout)
        shutil.rmtree(tools)
        r = self.install("--no-service", OPEN_MIC_CLAUDE=None)
        self.assertIn(f"claude is {FAKES}/claude, codex is {FAKES}/codex", r.stdout)

    def test_codex_is_looked_for_again_unless_it_was_turned_off(self):
        os.makedirs(os.path.dirname(self.plist))
        for installed, used in (("", os.path.join(FAKES, "codex")), ("off", "off.")):
            with self.subTest(installed):
                with open(self.plist, "wb") as f:
                    plistlib.dump({"EnvironmentVariables": {"OPEN_MIC_CODEX": installed}}, f)
                self.assertIn(f"codex is {used}\n", self.install("--no-service").stdout)

    def test_printed_commands_work_although_the_path_has_a_space(self):
        r = self.install()
        done = self.run_printed(r.stdout, "To use only Claude, run: ")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.job_settings()["OPEN_MIC_CODEX"], "off")
        done = self.run_printed(r.stdout, "Remove: ")
        self.assertIn("Open Mic removed", done.stdout, done.stderr)
        self.assertFalse(os.path.exists(self.plist))

    def test_a_node_claude_works_in_the_service(self):
        # claude from npm starts with "env node", and node is in a folder launchd does not know.
        nodes = os.path.join(self.home, "node", "bin")
        self.write(os.path.join(nodes, "node"),
                   f'#!/bin/bash\nshift\nexec /usr/bin/python3 "{FAKES}/claude" "$@"\n', 0o755)
        claude = self.write(os.path.join(self.home, "npm", "bin", "claude"),
                            "#!/usr/bin/env node\n", 0o755)
        # The link itself is kept, because a claude update moves what it points to.
        os.symlink(claude, os.path.join(self.home, "npm", "claude"))
        r = self.install(OPEN_MIC_CLAUDE="./npm/claude", PATH=f"{FAKES}:{nodes}:{SYSTEM_PATH}")
        self.assertNotIn("Warning", r.stdout + r.stderr)
        settings = self.job_settings()
        self.assertEqual(settings["OPEN_MIC_PATH"], nodes)
        self.assertEqual(settings["OPEN_MIC_CLAUDE"], os.path.join(os.path.realpath(self.home), "./npm/claude"))
        self.wait_for_answer("It was like really slow.", "<final>CLAUDE: It was like really slow.</final>")

    def signed_out_claude(self):
        return self.write(os.path.join(self.home, "bin", "claude"),
                          "#!/bin/bash\necho 'Invalid API key - Please run /login'\nexit 1\n", 0o755)

    def test_the_person_hears_that_codex_works_instead_of_claude(self):
        broken = self.signed_out_claude()
        r = self.install(OPEN_MIC_CLAUDE=broken)
        self.assertIn("Warning: Claude did not answer, but Codex did", r.stderr)
        for part in ("go to OpenAI", self.log):
            self.assertIn(part, r.stderr)
        self.assertIn('Codex removes the "like"', r.stdout)
        # The check starts the claude that failed, not the healthy one on PATH.
        check = self.run_command(["/bin/zsh", "-fc", r.stderr.split("Run ", 1)[1].split(" in a terminal")[0]])
        self.assertIn("Please run /login", check.stdout)
        # And an update, which keeps the failing one, says how to change to the healthy one.
        r = self.install(OPEN_MIC_CLAUDE=None)
        done = self.run_printed(r.stderr, "To use it instead, run: ")
        self.assertIn("Claude answered.", done.stdout)
        self.assertEqual(self.job_settings()["OPEN_MIC_CLAUDE"], os.path.join(FAKES, "claude"))

    def test_a_claude_that_starts_slowly_is_reported_as_working(self):
        self.write(os.path.join(self.home, "fake-claude.json"), '{"start-delay": 4}')
        r = self.install()  # Codex is ready much earlier
        self.assertIn("Claude answered.", r.stdout)
        self.assertNotIn("Warning", r.stdout + r.stderr)

    def test_a_claude_that_is_slow_once_is_reported_as_working(self):
        self.write(os.path.join(self.home, "fake-claude.json"), '{"answer": "hang", "times": 1}')
        # Both are asked after that, and the first answer counts. The real Codex is the slower one.
        self.write(os.path.join(self.home, "fake-codex.json"), '{"delay": 0.5}')
        r = self.install()
        self.assertIn("ask", self.read(os.path.join(self.home, "fake-codex.log")))
        self.assertIn("Claude answered.", r.stdout)
        self.assertNotIn("Warning", r.stdout + r.stderr)

    def test_without_any_model_there_is_a_warning_and_codex_stays_off(self):
        r = self.install(OPEN_MIC_CLAUDE=self.signed_out_claude(), OPEN_MIC_CODEX="off")
        self.assertIn("Warning: No model answered", r.stdout + r.stderr)
        self.assertIn("sign in", r.stdout + r.stderr)
        self.assertNotIn("OpenAI", r.stdout)
        self.assertEqual(self.hex()[0], ["open-mic", "lowercase"])
        self.install()  # an update without OPEN_MIC_CODEX keeps the choice
        self.assertEqual(self.job_settings()["OPEN_MIC_CODEX"], "off")
        self.assertFalse(os.path.exists(os.path.join(self.home, "fake-codex.log")))


class ExistingConfig(Sandbox):
    def test_selected_transformations_of_the_user_stop_the_install(self):
        cases = [("hex.config.ts", ["lowercase", "sig"], []), ("hex.config.js", ["sig"], []),
                 ("hex.config.ts", ["lowercase"], [("Slack", ["sig", "open-mic"])])]
        for name, default, modes in cases:
            for args in ([], ["--no-service"]):
                with self.subTest(name=name, default=default, modes=modes, args=args):
                    shutil.rmtree(self.dir, ignore_errors=True)
                    self.write(name, OWN_CONFIG)
                    self.set_hex(default, modes)
                    r = self.run_script("install.sh", *args)
                    self.assertEqual(r.returncode, 1, r.stdout)
                    self.assertIn("sig", r.stderr)
                    self.assertIn("Nothing was changed", r.stderr)
                    self.assertEqual(self.files(), [name])
                    self.assertEqual(self.read(name), OWN_CONFIG)
                    self.assertNothingInstalled()

    def test_a_javascript_config_is_moved_aside_and_comes_back(self):
        # Hex loads neither file when both hex.config.ts and hex.config.js exist.
        self.write("hex.config.js", OWN_CONFIG)
        self.install()
        self.assertEqual(self.files("hex.config.js")[0].rsplit(".", 1)[0], "hex.config.js.before-open-mic")
        self.assertIn("hex.config.ts", self.files())
        r = self.run_script("uninstall.sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.files("hex.config"), ["hex.config.js"])
        self.assertEqual(self.read("hex.config.js"), OWN_CONFIG)

    def test_uninstall_brings_the_config_back_after_an_interrupted_install(self):
        self.write("hex.config.js", OWN_CONFIG)
        # Ctrl-C after hex.config.js was moved aside and before hex.config.ts is written.
        r = self.run_script("install.sh", "--no-service", PATH=self.ctrl_c_at("cmp"))
        self.assertEqual(r.returncode, 130)
        self.assertNotIn("hex.config.ts", self.files())
        self.assertEqual(self.run_script("uninstall.sh").returncode, 0)
        self.assertEqual(self.files(), ["hex.config.js", "known-words.txt"])
        self.assertEqual(self.read("hex.config.js"), OWN_CONFIG)

    def test_a_linked_config_comes_back_as_a_link(self):
        target = os.path.join(self.home, "dotfiles", "hex.config.ts")
        config = os.path.join(self.dir, "hex.config.ts")
        os.makedirs(self.dir)
        os.symlink(target, config)
        for text in (None, OWN_CONFIG):  # None: the folder with the real file is not there
            with self.subTest(text):
                if text:
                    self.write(target, text)
                self.install("--no-service")
                self.assertFalse(os.path.islink(config))
                self.assertEqual(self.run_script("uninstall.sh").returncode, 0)
                self.assertEqual(os.readlink(config), target)
        self.assertEqual(self.read(target), OWN_CONFIG)

    def test_an_edited_open_mic_config_is_saved(self):
        self.install("--no-service")
        edited = self.read("hex.config.ts") + "// sig: my own addition\n"
        self.write("hex.config.ts", edited)
        r = self.install("--no-service", OPEN_MIC_PORT=str(free_port()))  # changes Open Mic's own part
        self.assertIn("was edited", r.stdout)
        backups = self.files("hex.config.ts.edited.")
        self.assertEqual([self.read(f) for f in backups], [edited])
        self.assertTrue(self.is_private(backups[0]))
        self.assertNotIn("my own addition", self.read("hex.config.ts"))
        # Uninstall saves an edited config as well, and never puts one back.
        os.rename(os.path.join(self.dir, backups[0]), os.path.join(self.dir, "hex.config.ts.edited.1"))
        self.write("hex.config.ts", edited)
        self.assertEqual(self.run_script("uninstall.sh").returncode, 0)
        self.assertEqual(len(self.files("hex.config.ts.edited.")), 2)
        self.assertNotIn("hex.config.ts", self.files())

    def test_an_edit_that_breaks_open_mics_own_part_is_repaired(self):
        self.install("--no-service")
        written = self.read("hex.config.ts")
        token = self.read("cleanup-token").strip()
        for name, damaged in (("wrong token", written.replace(token, "wrong")),
                              ("cut off", written[:len(written) // 2]),
                              ("another version", written.replace("SERVICE_LIMIT = 3500", "SERVICE_LIMIT = 8000"))):
            with self.subTest(name):
                self.write("hex.config.ts", damaged)
                self.install("--no-service")
                self.assertEqual(self.read("hex.config.ts"), written)
                saved = self.files("hex.config.ts.edited.")[0]
                self.assertEqual(self.read(saved), damaged)
                os.remove(os.path.join(self.dir, saved))

    def test_an_update_that_leaves_open_mics_part_alone_keeps_an_added_transformation(self):
        self.install("--no-service")
        edited = self.read("hex.config.ts").replace(
            "  transformations: {\n", '  transformations: {\n    sig: { name: "Sig", transform: async (text) => text },\n')
        self.assertIn("sig:", edited)
        self.write("hex.config.ts", edited)
        self.set_hex(["open-mic", "sig"])
        for _ in range(2):  # the first update must not take the edited config for its own
            r = self.install()
            self.assertIn("Your additions to hex.config.ts were kept", r.stdout)
            self.assertNotIn("Warning", r.stdout + r.stderr)
            self.assertEqual(self.read("hex.config.ts"), edited)
            self.assertEqual(self.post("Hello there."), "<final>Hello there.</final>")

    def test_an_update_that_changes_open_mics_part_stops_for_an_added_transformation(self):
        self.install("--no-service")
        edited = self.read("hex.config.ts") + "// sig: my own addition\n"
        self.write("hex.config.ts", edited)
        self.set_hex(["open-mic", "sig"])
        r = self.run_script("install.sh", OPEN_MIC_PORT=str(free_port()), OPEN_MIC_CODEX="off")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("sig", r.stderr)
        self.assertEqual(self.read("hex.config.ts"), edited)
        self.assertNothingInstalled()
        # The printed steps lead to a working install with the same choices.
        self.set_hex(["open-mic"])
        done = self.run_printed(r.stderr, "2. Run ")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.job_settings()["OPEN_MIC_CODEX"], "off")

    def test_a_config_without_a_stored_hash_is_saved_once(self):
        self.install("--no-service")
        os.remove(os.path.join(self.dir, ".open-mic-config.sha256"))
        self.install("--no-service")  # identical to the new one: nothing to save
        self.assertEqual(self.files("hex.config"), ["hex.config.ts"])
        self.write("hex.config.ts", MARKER)
        os.remove(os.path.join(self.dir, ".open-mic-config.sha256"))
        r = self.install("--no-service")
        self.assertIn("Your previous Open Mic config was saved as", r.stdout)
        self.assertNotIn("was edited", r.stdout)  # nobody knows that
        self.install("--no-service")
        self.assertEqual(len(self.files("hex.config.ts.edited.")), 1)

    def test_a_selected_transformation_nobody_provides_gives_a_warning(self):
        self.set_hex(["sig"])  # Hex rejects the whole list, so Open Mic would never run
        r = self.install()
        self.assertIn("Warning: Hex has transformations turned on that no config provides: sig",
                      r.stdout + r.stderr)


class FailedInstall(Sandbox):
    def test_hex_must_be_open(self):
        self.write("hex.config.ts", OWN_CONFIG)
        r = self.run_script("install.sh", FAKE_HEX_CLOSED="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Open Hex", r.stderr)
        self.assertEqual(self.files(), ["hex.config.ts"])
        self.assertNothingInstalled()

    def test_a_settings_change_hex_refuses_is_explained(self):
        r = self.run_script("install.sh", FAKE_HEX_REFUSES="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Hex did not accept the change", r.stderr)
        self.assertIn("approve the Open Mic config", r.stderr)
        self.assertNotIn("Open Mic is installed", r.stdout)
        self.assertEqual(self.post("Hello there."), "<final>Hello there.</final>")  # still running

    def test_a_busy_port_stops_a_first_install_before_any_change(self):
        self.write("hex.config.ts", OWN_CONFIG)
        with socket.socket() as other:
            other.bind(("127.0.0.1", self.port))
            other.listen()
            r = self.run_script("install.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"Port {self.port} is already in use", r.stderr)
        self.assertEqual(self.files(), ["hex.config.ts"])
        self.assertNothingInstalled()

    def test_another_program_never_gets_the_token(self):
        self.install()
        seen = []

        class Other(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.headers.get("authorization"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"hi")

            def log_message(self, *a):
                pass

        other = HTTPServer(("127.0.0.1", 0), Other)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        r = self.run_script("install.sh", OPEN_MIC_PORT=str(other.server_port))
        self.assertEqual(r.returncode, 1)
        self.assertIn("already in use", r.stderr)
        self.assertEqual(seen, [])
        self.assertEqual(self.plist_port(), str(self.port))
        self.assertEqual(self.post("Hello there."), "<final>Hello there.</final>")

    def test_a_first_install_that_cannot_start_leaves_nothing_running(self):
        self.write("hex.config.ts", OWN_CONFIG)
        self.switch("fail-bootstrap", 99)
        r = self.run_script("install.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("launchd would not start", r.stderr)
        self.assertEqual(self.launchctl_calls().count("bootstrap"), 5)
        self.assertEqual(self.read("hex.config.ts"), OWN_CONFIG)
        self.assertNotIn("approve", r.stderr)
        self.assertNothingInstalled()

    def test_the_advice_after_a_failure_keeps_codex_off(self):
        with socket.socket() as other:
            other.bind(("127.0.0.1", self.port))
            other.listen()
            busy = self.run_script("install.sh", OPEN_MIC_CODEX="off")
        self.switch("fail-bootstrap", 5)
        refused = self.run_script("install.sh", OPEN_MIC_CODEX="off")
        for r, advice in ((busy, "Stop that program and run "), (refused, "To try again, run ")):
            with self.subTest(advice):
                self.assertNothingInstalled()  # so "off" is stored nowhere
                done = self.run_printed(r.stderr, advice)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.job_settings()["OPEN_MIC_CODEX"], "off")
            self.run_script("uninstall.sh")
            os.remove(self.state + ".calls")

    def test_only_open_mics_exact_reply_counts(self):
        # The program answers other text and then hangs. The install must still end.
        self.write(os.path.join(self.repo, "src", "open-mic-server.py"), WRONG_SERVICE)
        r = self.run_script("install.sh", OPEN_MIC_CODEX="off")
        self.assertEqual(r.returncode, 1)
        self.assertIn("did not answer", r.stderr)
        self.assertIn("OPEN_MIC_CODEX=off", r.stderr.split("To try again, run ")[-1])
        self.assertNotIn("hex.config.ts", self.files())
        self.assertFalse(self.answers(self.port))
        self.assertNothingInstalled()

    def test_a_failed_upgrade_brings_the_old_service_back(self):
        self.install()
        self.write("cleanup-prompt.txt", "the old prompt\n")
        config = self.read("hex.config.ts")
        self.switch("fail-bootstrap", 5)  # every try of the new job, but not the old one
        new = free_port()
        r = self.run_script("install.sh", OPEN_MIC_PORT=str(new))
        self.assertEqual(r.returncode, 1)
        self.assertIn("Your previous Open Mic was started again.\n", r.stderr)
        self.assertEqual(self.plist_port(), str(self.port))
        self.assertEqual(self.read("cleanup-prompt.txt"), "the old prompt\n")
        self.assertEqual(self.read("hex.config.ts"), config)
        self.wait_for_port()
        self.assertEqual(self.post("Hello there."), "<final>Hello there.</final>")

    def test_the_old_service_is_not_said_to_work_while_its_port_is_taken(self):
        self.install()
        self.stop_service()  # for launchd the job is still there
        self.wait_for_port(open=False)
        with socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind(("127.0.0.1", self.port))
            other.listen(50)
            r = self.run_script("install.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"Port {self.port} is already in use", r.stderr)
        self.assertIn(f"It cannot work until port {self.port} is free", r.stderr)

    def test_a_second_ctrl_c_does_not_stop_the_undo(self):
        self.install()
        # seq runs while the old job is stopped, and again while the undo stops the new one.
        r = self.run_script("install.sh", OPEN_MIC_PORT=str(free_port()), PATH=self.ctrl_c_at("seq"))
        self.assertEqual(r.returncode, 130)
        self.assertIn("Your previous Open Mic was started again.", r.stderr)
        self.assertEqual(self.plist_port(), str(self.port))
        self.wait_for_port()
        self.assertEqual(self.post("Hello there."), "<final>Hello there.</final>")


class Uninstall(Sandbox):
    def test_everything_open_mic_added_is_removed(self):
        self.install()
        self.set_hex(["lowercase", "open-mic"], [("Slack", ["open-mic", "sig"]), ("Code", ["sig"])])
        self.write(os.path.join("__pycache__", "cleanup_rules.cpython-39.pyc"), "")
        self.assertTrue(os.path.exists(self.log))
        login = self.write(os.path.join(self.home, ".codex", "auth.json"), "{}")
        cache = os.path.join(self.home, "Library", "Caches", "open-mic")
        self.assertTrue(os.path.islink(os.path.join(cache, "codex", "auth.json")))
        r = self.run_script("uninstall.sh")
        self.assertFalse(os.path.exists(cache))
        self.assertTrue(os.path.exists(login))  # only the link to the sign-in is removed
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.files(), ["known-words.txt"])
        self.assertFalse(os.path.exists(self.plist))
        self.assertFalse(os.path.exists(self.log))
        self.assertFalse(self.answers(self.port))
        self.assertEqual(self.hex(), (["lowercase"], {"Slack": ["sig"], "Code": ["sig"]}))
        self.assertIn("Open Mic removed", r.stdout)
        self.assertIn("known-words.txt", r.stdout)

    def test_only_changed_settings_are_written(self):
        self.install("--no-service")
        self.set_hex(["open-mic"], [("Code", ["sig"])])
        self.assertEqual(self.run_script("uninstall.sh").returncode, 0)
        self.assertEqual(self.hex_changes(), ["settings set dictation_processing.default_mode"])

    def test_the_newest_config_from_before_open_mic_comes_back(self):
        self.install("--no-service")
        self.write("hex.config.ts.before-open-mic.20260101000000", "older")
        self.write("hex.config.js.before-open-mic.20260102000000", "newer")
        self.assertEqual(self.run_script("uninstall.sh").returncode, 0)
        self.assertEqual(self.read("hex.config.js"), "newer")
        # Hex loads neither when both exist, so the other one stays a backup.
        self.assertEqual(self.files("hex.config.ts"), ["hex.config.ts.before-open-mic.20260101000000"])

    def test_a_config_open_mic_did_not_write_is_left_alone(self):
        # Also when there is an older backup, which would replace it or stop Hex from loading it.
        old = self.write("hex.config.ts.before-open-mic.20260101000000", "older")
        for name in ("hex.config.ts", "hex.config.js"):
            with self.subTest(name):
                own = self.write(name, OWN_CONFIG)
                self.assertEqual(self.run_script("uninstall.sh").returncode, 0)
                self.assertEqual(self.files(), sorted([name, os.path.basename(old)]))
                self.assertEqual(self.read(name), OWN_CONFIG)
                os.remove(own)

    def test_hex_closed_or_refusing_is_reported_after_the_files_are_gone(self):
        for problem in ("FAKE_HEX_CLOSED", "FAKE_HEX_REFUSES"):
            with self.subTest(problem):
                self.set_hex(["open-mic"], [("Slack", ["open-mic"])])
                self.install("--no-service")
                r = self.run_script("uninstall.sh", **{problem: "1"})
                self.assertEqual(r.returncode, 1)
                self.assertIn("turn off Open Mic cleanup", r.stdout + r.stderr)
                self.assertEqual(self.files(), ["known-words.txt"])
        # Running it again with Hex open finishes the job.
        self.assertEqual(self.run_script("uninstall.sh").returncode, 0)
        self.assertEqual(self.hex(), ([], {"Slack": []}))

    def test_nothing_installed_is_said(self):
        r = self.run_script("uninstall.sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Open Mic was not installed", r.stdout)
        self.assertNotIn("Kept", r.stdout)

    def test_removing_a_copy_leaves_the_installed_service_alone(self):
        self.install()
        installed = self.files()
        copy = os.path.join(self.home, "copy")
        self.install("--no-service", OPEN_MIC_DIR=copy)
        r = self.run_script("uninstall.sh", OPEN_MIC_DIR=copy)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.listdir(copy), ["known-words.txt"])
        self.assertIn(f"The Open Mic service in {self.dir} and the Hex settings were left as they are", r.stdout)
        self.assertEqual(self.files(), installed)
        self.assertEqual(self.hex()[0], ["open-mic", "lowercase"])
        self.assertEqual(self.post("Hello there."), "<final>Hello there.</final>")
        # The service's own folder, written in another way, is not a copy.
        r = self.run_script("uninstall.sh", OPEN_MIC_DIR=self.dir + "/")
        self.assertIn("Open Mic removed", r.stdout)
        self.assertFalse(os.path.exists(self.plist))
        self.assertEqual(self.hex()[0], ["lowercase"])

    def test_the_folder_is_read_from_the_job(self):
        # Earlier versions could run the service from another folder.
        other = os.path.join(self.home, "elsewhere")
        self.install("--no-service", OPEN_MIC_DIR=other)
        os.makedirs(os.path.dirname(self.plist))
        with open(self.plist, "wb") as f:
            plistlib.dump({"EnvironmentVariables": {"OPEN_MIC_DIR": other}}, f)
        # Ctrl-C before the files are removed: the next run must still find them.
        self.assertNotEqual(self.run_script("uninstall.sh", PATH=self.ctrl_c_at("shasum")).returncode, 0)
        self.assertEqual(self.run_script("uninstall.sh").returncode, 0)
        self.assertEqual(os.listdir(other), ["known-words.txt"])


if __name__ == "__main__":
    unittest.main()
