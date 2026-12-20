#!/usr/bin/python3
"""Open Mic: dictation cleanup service for Hex.

Each dictation first goes through the instant rules in cleanup_rules.py. Only
what they flag goes to Claude Haiku, through a `claude` process kept warm so
it skips Claude's ~1.5 s startup. Listens on 127.0.0.1 only and requires the
token from TOKEN_FILE. Each process handles at most MAX_TURNS transcripts, then
is replaced by a spare that was started in advance.

Settings come from the environment, which install.sh writes into the launchd job:
OPEN_MIC_DIR (default ~/.config/hex), OPEN_MIC_PORT (default 47821),
OPEN_MIC_CLAUDE (default: `claude` on PATH, then ~/.local/bin/claude).
"""
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = os.path.expanduser("~")
CONFIG_DIR = os.environ.get("OPEN_MIC_DIR") or os.path.join(HOME, ".config/hex")
PROMPT_FILE = os.path.join(CONFIG_DIR, "cleanup-prompt.txt")
TOKEN_FILE = os.path.join(CONFIG_DIR, "cleanup-token")
CLAUDE = (os.environ.get("OPEN_MIC_CLAUDE") or shutil.which("claude")
          or os.path.join(HOME, ".local/bin/claude"))
PORT = int(os.environ.get("OPEN_MIC_PORT") or 47821)
MAX_TURNS = 1
MAX_AGE_S = 20 * 60        # never use a worker older than this
REFRESH_AFTER_S = 10 * 60  # replace idle workers in the background after this
CHECK_EVERY_S = 30
REPLY_TIMEOUT_S = 15


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


class Worker:
    def __init__(self):
        self.prompt_mtime = os.path.getmtime(PROMPT_FILE)
        self.started = time.time()
        self.turns = 0
        self.lines = queue.Queue()
        self.proc = subprocess.Popen(
            [CLAUDE, "-p", "--model", "haiku", "--effort", "low",
             "--system-prompt-file", PROMPT_FILE,
             "--setting-sources", "", "--strict-mcp-config", "--tools", "",
             "--disable-slash-commands", "--no-session-persistence",
             "--input-format", "stream-json", "--output-format", "stream-json",
             "--verbose"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={"PATH": os.path.dirname(CLAUDE) + ":/usr/bin:/bin", "HOME": HOME, "USER": os.environ.get("USER", "")},
            cwd="/tmp", text=True, bufsize=1,
        )
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def age(self):
        return time.time() - self.started

    def usable(self):
        return (self.proc.poll() is None
                and self.turns < MAX_TURNS
                and time.time() - self.started < MAX_AGE_S
                and os.path.getmtime(PROMPT_FILE) == self.prompt_mtime)

    def ask(self, text):
        self.turns += 1
        msg = {"type": "user", "message": {"role": "user",
               "content": f"<transcript>\n{text}\n</transcript>"}}
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        deadline = time.time() + REPLY_TIMEOUT_S
        while True:
            line = self.lines.get(timeout=max(0.1, deadline - time.time()))
            if line is None:
                raise RuntimeError("claude exited")
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "result":
                if event.get("is_error"):
                    raise RuntimeError(str(event.get("result"))[:200])
                return (event.get("result") or "").strip()

    def stop(self):
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
            self.proc.wait()


class Pool:
    def __init__(self):
        self.lock = threading.Lock()
        self.current = Worker()
        self.spare = Worker()

    def _rotate(self):
        retired = [self.current]
        if self.spare.usable():
            self.current = self.spare
        else:
            retired.append(self.spare)
            self.current = Worker()
        self.spare = Worker()
        for old in retired:
            threading.Thread(target=old.stop, daemon=True).start()

    def keep_fresh(self):
        """Replace stale or used workers in the background, so a dictation
        never waits for a new claude to start after a pause."""
        while True:
            time.sleep(CHECK_EVERY_S)
            with self.lock:
                if self.spare.proc.poll() is not None or self.spare.age() > REFRESH_AFTER_S:
                    old, self.spare = self.spare, Worker()
                    threading.Thread(target=old.stop, daemon=True).start()
                if not self.current.usable() or self.current.age() > REFRESH_AFTER_S:
                    self._rotate()

    def clean(self, text):
        with self.lock:
            if not self.current.usable():
                self._rotate()
            try:
                return self.current.ask(text)
            except Exception:
                self.current.proc.kill()
                self._rotate()
                raise


sys.path.insert(0, CONFIG_DIR)
import cleanup_rules  # noqa: E402  instant rules; flags mean "needs Claude"

TOKEN = open(TOKEN_FILE).read().strip()
POOL = Pool()
threading.Thread(target=POOL.keep_fresh, daemon=True).start()

HEX = shutil.which("hex") or "/Applications/Hex.app/Contents/MacOS/hex"


def refresh_vocabulary():
    """Treat every word of Hex's vocabulary as spelled correctly, so names you
    taught Hex don't send a dictation to Claude. Rechecked every 10 minutes."""
    while True:
        try:
            out = subprocess.run([HEX, "vocabulary", "list", "--json"],
                                 capture_output=True, text=True, timeout=10).stdout
            words = set()
            for entry in json.loads(out).get("entries", []):
                words.update(w.lower() for w in re.findall(r"[A-Za-z']+", entry.get("term", "")))
            cleanup_rules.EXTRA_KNOWN = words
        except Exception as e:  # Hex not running yet: keep the last list
            log("vocabulary not loaded:", e)
        time.sleep(600)


threading.Thread(target=refresh_vocabulary, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/clean" or self.headers.get("authorization") != f"Bearer {TOKEN}":
            self.send_error(403)
            return
        body = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
        started = time.time()
        try:
            ruled, flags = cleanup_rules.clean(body)
        except Exception as e:  # a rules bug must never block dictation
            ruled, flags = "", [f"rules-error: {e}"]
        if not flags:
            log(f"rules only in {(time.time() - started) * 1000:.1f} ms")
            self._reply(f"<final>{ruled}</final>")
            return
        log("to Claude:", ",".join(flags))
        try:
            out = POOL.clean(body)
            if not out:
                raise RuntimeError("empty reply")
        except Exception as e:
            log("error", e)
            self.send_error(502)
            return
        log(f"cleaned in {time.time() - started:.2f}s")
        self._reply(out)

    def _reply(self, out):
        data = out.encode()
        self.send_response(200)
        self.send_header("content-type", "text/plain; charset=utf-8")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    log(f"listening on 127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
