"""The Open Mic service, run for real against stand-in claude and hex commands.

Run from the repository root: python3 -m unittest discover -s tests
"""
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
FAKES = os.path.join(ROOT, "tests", "fakes")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Service(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        for f in ("cleanup_rules.py", "cleanup-prompt.txt", "known-words.txt", "open-mic-server.py"):
            shutil.copy(os.path.join(ROOT, "src", f), cls.dir)
        cls.token = "t0k3n"
        with open(os.path.join(cls.dir, "cleanup-token"), "w") as f:
            f.write(cls.token)
        state = os.path.join(cls.dir, "hex-state.json")
        with open(state, "w") as f:
            json.dump({"transformations": []}, f)
        cls.port = free_port()
        env = dict(os.environ, OPEN_MIC_DIR=cls.dir, OPEN_MIC_PORT=str(cls.port),
                   OPEN_MIC_CLAUDE=os.path.join(FAKES, "claude"), FAKE_HEX_STATE=state,
                   PATH=FAKES + ":/usr/bin:/bin")
        cls.proc = subprocess.Popen(["/usr/bin/python3", os.path.join(cls.dir, "open-mic-server.py")],
                                    env=env, stderr=subprocess.DEVNULL)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        time.sleep(0.5)  # let the vocabulary thread read the stand-in hex

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(5)
        shutil.rmtree(cls.dir, ignore_errors=True)

    def post(self, text, token=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/clean", data=text.encode(),
            headers={"authorization": f"Bearer {token or self.token}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read().decode()

    def test_wrong_token_is_refused(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.post("Hello there.", token="wrong")
        self.assertEqual(e.exception.code, 403)

    def test_rules_answer_without_claude(self):
        self.assertEqual(self.post("Um, can you check the the logs please?"),
                         "<final>Can you check the logs please?</final>")

    def test_flagged_text_goes_to_claude(self):
        self.assertEqual(self.post("It was like really slow."),
                         "<final>CLAUDE: It was like really slow.</final>")

    def test_hex_vocabulary_words_stay_on_the_rules_path(self):
        # "Zorblax" is unknown to the dictionary but in the stand-in Hex vocabulary.
        self.assertEqual(self.post("Ask Zorblax about the release."),
                         "<final>Ask Zorblax about the release.</final>")

    def test_every_claude_request_is_answered(self):
        # Each worker answers once and is replaced, so a run of requests
        # exercises the rotation; every one must still get its own answer.
        for i in range(4):
            self.assertEqual(self.post(f"Item {i} was like slow."),
                             f"<final>CLAUDE: Item {i} was like slow.</final>")


if __name__ == "__main__":
    unittest.main()
