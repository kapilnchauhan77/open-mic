"""install.sh --no-service and uninstall.sh, run in a temporary home folder with
stand-in claude and hex commands. Never touches the real ~/.config/hex or Hex.

Run from the repository root: python3 -m unittest discover -s tests
"""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
FAKES = os.path.join(ROOT, "tests", "fakes")


class InstallAndUninstall(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="open mic home ")  # a space, like many real paths
        self.dir = os.path.join(self.home, ".config", "hex")
        self.state = os.path.join(self.home, "hex-state.json")
        with open(self.state, "w") as f:
            json.dump({"name": "Global", "transformations": ["trim-whitespace", "open-mic"]}, f)
        self.env = dict(os.environ, HOME=self.home, OPEN_MIC_CLAUDE=os.path.join(FAKES, "claude"),
                        FAKE_HEX_STATE=self.state, PATH=FAKES + ":/usr/bin:/bin:/usr/sbin:/sbin")
        self.env.pop("OPEN_MIC_DIR", None)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def run_script(self, *args):
        return subprocess.run([os.path.join(ROOT, args[0]), *args[1:]], env=self.env,
                              capture_output=True, text=True, timeout=120)

    def read(self, name):
        with open(os.path.join(self.dir, name)) as f:
            return f.read()

    def test_install_writes_a_working_private_config(self):
        r = self.run_script("install.sh", "--no-service")
        self.assertEqual(r.returncode, 0, r.stderr)
        for f in ("cleanup_rules.py", "cleanup-prompt.txt", "known-words.txt", "open-mic-server.py"):
            self.assertTrue(os.path.exists(os.path.join(self.dir, f)), f)
        config = self.read("hex.config.ts")
        token = self.read("cleanup-token").strip()
        self.assertNotIn("__", config)  # every placeholder filled
        self.assertIn(f'const TOKEN = "{token}"', config)
        self.assertIn(os.path.join(self.dir, "cleanup-prompt.txt"), config)
        self.assertEqual(len(token), 32)
        for secret in ("cleanup-token", "hex.config.ts"):  # only the user can read the token
            mode = stat.S_IMODE(os.stat(os.path.join(self.dir, secret)).st_mode)
            self.assertEqual(mode & 0o077, 0, secret)

    def test_install_keeps_the_users_own_files(self):
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, "hex.config.ts"), "w") as f:
            f.write("// my own transforms\n")
        with open(os.path.join(self.dir, "known-words.txt"), "w") as f:
            f.write("kubernetes\n")
        self.assertEqual(self.run_script("install.sh", "--no-service").returncode, 0)
        backups = [f for f in os.listdir(self.dir) if f.startswith("hex.config.ts.before-open-mic")]
        self.assertEqual(len(backups), 1)
        with open(os.path.join(self.dir, backups[0])) as f:
            self.assertEqual(f.read(), "// my own transforms\n")
        self.assertEqual(self.read("known-words.txt"), "kubernetes\n")

    def test_token_stays_private_when_a_readable_config_existed(self):
        os.makedirs(self.dir)
        path = os.path.join(self.dir, "hex.config.ts")
        with open(path, "w") as f:
            f.write("// Written by Open Mic, from an older install\n")
        os.chmod(path, 0o644)
        self.assertEqual(self.run_script("install.sh", "--no-service").returncode, 0)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode) & 0o077, 0)

    def test_any_folder_name_is_written_exactly(self):
        odd = os.path.join(self.home, 'a & b | "c" \\ d')
        self.env["OPEN_MIC_DIR"] = odd
        r = self.run_script("install.sh", "--no-service")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(odd, "hex.config.ts")) as f:
            line = next(l for l in f if l.startswith("const PROMPT_FILE = "))
        self.assertEqual(json.loads(line[len("const PROMPT_FILE = "):]),
                         os.path.join(odd, "cleanup-prompt.txt"))

    def test_reinstall_keeps_the_token_and_makes_no_new_backup(self):
        self.run_script("install.sh", "--no-service")
        token = self.read("cleanup-token")
        self.assertEqual(self.run_script("install.sh", "--no-service").returncode, 0)
        self.assertEqual(self.read("cleanup-token"), token)
        self.assertFalse([f for f in os.listdir(self.dir) if f.startswith("hex.config.ts.before")])

    def test_uninstall_removes_open_mic_and_keeps_the_rest(self):
        self.run_script("install.sh", "--no-service")
        backup = os.path.join(self.dir, "hex.config.ts.before-open-mic.1")
        with open(backup, "w") as f:
            f.write("old")
        r = self.run_script("uninstall.sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        for f in ("cleanup_rules.py", "cleanup-prompt.txt", "open-mic-server.py", "cleanup-token"):
            self.assertFalse(os.path.exists(os.path.join(self.dir, f)), f)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "known-words.txt")))
        # The config the user had before Open Mic is back in place.
        self.assertEqual(self.read("hex.config.ts"), "old")
        self.assertFalse(os.path.exists(backup))
        with open(self.state) as f:
            self.assertEqual(json.load(f)["transformations"], ["trim-whitespace"])

    def test_uninstall_leaves_a_config_open_mic_did_not_write(self):
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, "hex.config.ts"), "w") as f:
            f.write("// my own transforms\n")
        self.assertEqual(self.run_script("uninstall.sh").returncode, 0)
        self.assertEqual(self.read("hex.config.ts"), "// my own transforms\n")


if __name__ == "__main__":
    unittest.main()
