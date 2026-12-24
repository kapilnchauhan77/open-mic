#!/usr/bin/python3
"""Open Mic: dictation cleanup service for Hex.

Each dictation first goes through the instant rules in cleanup_rules.py. Only
what they flag goes to a model: Claude Haiku, or Codex while Claude cannot
answer. Both run as command line programs that are started in advance, because
starting takes longer than answering. Each process answers one dictation and is
then replaced. When no model answers within MAX_WAIT_S, the rules' own text is
returned, so a dictation is never lost and never waits long.

Listens on 127.0.0.1 only and requires the token from TOKEN_FILE.
POST /clean takes the dictation as UTF-8 text and answers with one
<final>...</final> block. The header x-open-mic-source says where it came from:
`rules`, `claude`, `codex`, or `partial` (no model answered, rules text returned).

Settings come from the environment, which install.sh writes into the launchd job:
OPEN_MIC_DIR (default ~/.config/hex), OPEN_MIC_PORT (default 47821),
OPEN_MIC_CLAUDE, OPEN_MIC_CODEX and OPEN_MIC_HEX (paths of the commands, `off`
for no Codex), OPEN_MIC_PATH (extra folders for the models' PATH) and
OPEN_MIC_NOTIFIER (`off` for no notices).
"""
import collections
import hmac
import json
import os
import queue
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.2.0"
HOME = os.path.expanduser("~")
CONFIG_DIR = os.environ.get("OPEN_MIC_DIR") or os.path.join(HOME, ".config/hex")
PROMPT_FILE = os.path.join(CONFIG_DIR, "cleanup-prompt.txt")
TOKEN_FILE = os.path.join(CONFIG_DIR, "cleanup-token")
PORT = int(os.environ.get("OPEN_MIC_PORT") or 47821)
CLAUDE_COMMAND = os.environ.get("OPEN_MIC_CLAUDE") or shutil.which("claude") or os.path.join(HOME, ".local/bin/claude")
CODEX_COMMAND = os.environ.get("OPEN_MIC_CODEX") or shutil.which("codex") or "off"
FOLDERS = ["~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"]  # if a command is no longer where it was
CODEX_LOGIN = os.path.join(HOME, ".codex/auth.json")
CODEX_DIR = os.path.join(HOME, "Library/Caches/open-mic/codex")  # Codex settings that only Open Mic uses
HEX = os.environ.get("OPEN_MIC_HEX") or shutil.which("hex") or "/Applications/Hex.app/Contents/MacOS/hex"
HEX_RUNS = ["/usr/bin/pgrep", "-x", "hex"]
HEX_SUPPORT = os.path.join(HOME, "Library/Application Support/hex")  # where Hex keeps its state
EXTRA_PATH = os.environ.get("OPEN_MIC_PATH") or ""
NOTIFIER = os.environ.get("OPEN_MIC_NOTIFIER") or "/usr/bin/osascript"

MAX_AGE_S = 60 * 60        # never use a worker older than this
REFRESH_AFTER_S = 45 * 60  # replace idle workers in the background after this
CHECK_EVERY_S = 5          # also the longest a Mac that woke up is without a warm worker
SETTLED_S = 25             # a worker that lived this long proves that starting works
READY_AFTER_S = 10         # by then a worker is ready, even if it never said so
BACK_OFF_S = 30            # after a failed start, doubling up to BACK_OFF_MAX_S
BACK_OFF_MAX_S = 5 * 60

MAX_WAIT_S = 1.5           # for the models. After that the rules' text is returned
WAIT_PER_WORD_S = 0.01     # more for each word after the first LONG_WORDS
LONG_WORDS = 40
LONGEST_WAIT_S = 2.5
BACKUP_NEEDS_S = 0.7       # ask a second model only with this much time left
RECHECK_S = 60             # a model with a lasting problem is left alone for this long
PAUSE_S = 5                # after a second passing failure in a row, doubling up to RECHECK_S
TROUBLE_S = 3 * 60         # after a passing failure, both models are asked at once for this long
TELL_AFTER = 3             # failures in a row, before the person hears of a passing problem
NOTICE_EVERY_S = 10 * 60   # at most one notification in this time

APPROVAL_CHECK_S = 20       # look this often whether Hex waits for the person's approval
APPROVAL_AGAIN_S = 60 * 60  # tell them again after this

VOCABULARY_EVERY_S = 10 * 60
VOCABULARY_RETRY_S = 15    # after a failure, doubling up to VOCABULARY_EVERY_S
MAX_BODY_BYTES = 200000
MAX_LOG_BYTES = 1000000

sys.path.insert(0, CONFIG_DIR)
import cleanup_rules  # noqa: E402  instant rules; flags mean "needs a model"


def log(*parts):
    line = " ".join(str(p) for p in parts).replace("\n", " ")
    try:
        sys.stderr.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
        sys.stderr.flush()
    except (OSError, ValueError):  # a full disk must not stop a dictation
        pass


def now():
    """Seconds that keep counting while the Mac sleeps and never jump with the clock."""
    return time.clock_gettime(time.CLOCK_MONOTONIC)


def in_background(function, *args):
    threading.Thread(target=function, args=args, daemon=True).start()


def describe(error):
    """The type and place of an unexpected error. Its message may quote the dictation."""
    frame = traceback.extract_tb(error.__traceback__)[-1]
    return f"{type(error).__name__} at {os.path.basename(frame.filename)} line {frame.lineno}"


COMMON_WORDS = {"the", "and", "for", "you", "are", "was", "not", "can", "has", "have", "had", "but", "with",
                "this", "that", "your", "from", "will", "our", "its", "it's"}


# Keys and tokens. Names of options and models are as long, but they help to find the cause.
SECRET = re.compile(r"(?i:\b(?:bearer|basic) (?!auth|token|credential))[\w+/=.-]{8,}|\bsk-\S+|(?<=://)[^\s/@]+(?=@)|"
                    r"(?<![\w-])(?!--|claude-|gpt-)(?=[\w+=-]*[0-9])(?=[\w+=-]*[A-Za-z])[\w+=-]{20,}|[A-Za-z0-9+=]{24,}")


def without_dictation(message, text):
    """The message on one line without keys, or a stand-in when it repeats any telling word of the dictation."""
    message = SECRET.sub("(hidden)", " ".join(str(message).split()))
    lowered = message.lower()
    words = set(re.findall(r"[^\W_]{3,}|\d+", text.lower())) - COMMON_WORDS
    # A dictation of only short or common words has none to look for, so nothing is certain then.
    if text.strip() and (not words or any(w in lowered for w in words)):
        return "message not logged, it repeats dictated words"
    return message


# Why a model could not answer, in the words used for the log and the notification.
REASONS = {
    "limit": "the {} usage limit is reached",
    "signed-out": "{} is not signed in",
    "missing": "the {} command was not found",
    "no-prompt": "cleanup-prompt.txt is missing, run install.sh again",
    "timeout": "{} is too slow or does not answer",
    "starting": "{} is still starting",
    "exited": "the {} command stops with an error",
    "refused": "{} answers with an error",
    "unusable": "the answer from {} could not be used",
}
LASTING = {"limit", "signed-out", "missing", "no-prompt"}  # these do not pass by themselves within minutes


def reason(kind, name):
    return REASONS[kind].format(name)


class ModelError(Exception):
    """A model gave no usable answer. `kind` is a key of REASONS."""

    outdated = False  # signed out, but the worker is so old that it may not know a new sign-in

    def __init__(self, kind, detail=""):
        super().__init__(kind + (f" ({detail})" if detail else ""))
        self.kind = kind


def error_kind(message, otherwise):
    message = message.lower()
    if "not your usage limit" in message:  # the server is busy, which passes
        return otherwise
    if re.search(r"\blog(ged)?[ -]?in\b|\bsign(ed)?[ -]?in\b|auth|api key|credentials", message):
        return "signed-out"
    if re.search(r"\b(usage|rate|weekly|daily|hour|session|your|opus|spending|spend) ?limit|credit balance|"
                 r"\bout of (extra )?usage|\breached your .*limit", message):
        return "limit"
    return otherwise


def find_command(saved):
    """The command saved at install time, or the one of that name in the usual folders."""
    for path in [saved] + [os.path.join(os.path.expanduser(f), os.path.basename(saved)) for f in FOLDERS]:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise FileNotFoundError(2, "no such command", saved)


def read_file(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def transcript(text):
    return f"<transcript>\n{text}\n</transcript>"


class Worker:
    """One process of a model's command. It answers one dictation.

    A subclass says how to start the command (`command`, `environment`), what to
    send (`begin`, `question`) and what each line it prints means (`understand`).
    """

    def __init__(self, path):
        self.name = os.path.basename(path)
        self.prompt_mtime = os.path.getmtime(PROMPT_FILE)
        self.started = now()
        self.can_ask = threading.Event()  # the command takes a question now, or has ended
        self.said_ready = False
        self.outcome = queue.Queue()      # one (answer, None) or (None, ModelError)
        self.text = ""                    # the dictation once it was sent, kept out of the log
        self.tail = ""                    # the end of what the command printed outside its answers
        folders = [EXTRA_PATH, os.path.dirname(path), "/usr/bin", "/bin"]
        env = {"PATH": ":".join(f for f in folders if f), "HOME": HOME, "USER": os.environ.get("USER", "")}
        self.proc = subprocess.Popen(
            [path] + self.command(), env=dict(env, **self.environment()), cwd="/tmp",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", bufsize=1,
            start_new_session=True,  # so that stop() also ends what the command started
        )
        self.complaints = threading.Thread(target=self._read_complaints, daemon=True)
        self.complaints.start()
        in_background(self._read_answers)

    def environment(self):
        return {}

    def _read_answers(self):
        self.begin()
        try:
            for line in self.proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    self._note(line)
                    continue
                if isinstance(event, dict):
                    self.understand(event)
        except Exception as e:  # a new version of the command may answer in another form
            self.failed("refused", describe(e))
        finally:
            code = self._exit_code()
            words = without_dictation(self.tail, self.text) or "no message"
            self.failed(error_kind(self.tail, "exited"), f"exit code {code}: {words}")

    def _read_complaints(self):
        for line in self.proc.stderr:  # read all the time, a full pipe would block the command
            self._note(line)

    def _note(self, line):
        self.tail += line
        if len(self.tail) > 600:  # cut between words, half a word could not be recognised as dictated
            self.tail = self.tail[-600:].partition(" ")[2]

    def _exit_code(self):
        try:
            code = self.proc.wait(timeout=0.3)
        except subprocess.TimeoutExpired:
            code = "unknown"
        self.complaints.join(0.3)
        return code

    def is_ready(self):
        self.said_ready = True
        log(f"{self.name} is ready after {self.age():.1f} s")
        self.can_ask.set()

    def answered(self, answer):
        self.outcome.put((answer, None))

    def failed(self, kind, message):
        self.outcome.put((None, ModelError(kind, without_dictation(message, self.text)[:200])))
        self.can_ask.set()

    def alive(self):
        return self.proc.poll() is None

    def age(self):
        return now() - self.started

    def warm(self):
        return self.said_ready or self.age() > READY_AFTER_S

    def usable(self):
        """Fit for a dictation. Something in `outcome` before any question is a failure."""
        return self.alive() and self.outcome.empty() and self.age() < MAX_AGE_S and not self._prompt_changed()

    def _prompt_changed(self):
        try:
            return os.path.getmtime(PROMPT_FILE) != self.prompt_mtime
        except OSError:  # this worker has already read it
            return False

    def last_words(self):
        """Why a worker that nobody asked anything is of no use."""
        try:
            return self.outcome.get(timeout=1)[1]
        except queue.Empty:
            return "no message"

    def send(self, message):
        try:
            self.proc.stdin.write(json.dumps(message) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):  # the command ended; _read_answers reports it
            pass

    def ask(self, text, deadline):
        """The answer to one dictation, or ModelError. Never takes longer than the deadline."""
        started = now()
        try:
            if not self.can_ask.wait(max(deadline - started, 0)):
                raise queue.Empty
            if self.outcome.empty():
                self.text = text
                # A command that does not read would block this write once the pipe is full.
                in_background(self.send, self.question(text))
            answer, error = self.outcome.get(timeout=max(deadline - now(), 0))
        except queue.Empty:
            kind = "timeout" if self.text or self.warm() else "starting"
            raise ModelError(kind, f"no answer in {now() - started:.2f} s") from None
        if error:
            raise error
        return answer

    def _signal(self, number):
        try:
            os.killpg(self.proc.pid, number)
        except OSError:
            pass

    def stop(self, at_once=False):
        """End the process and wait for it. Closing its input lets the command finish by itself."""
        if at_once:
            self._signal(signal.SIGKILL)
        killer = threading.Timer(5, self._signal, [signal.SIGKILL])
        killer.daemon = True
        killer.start()
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        self.proc.wait()
        killer.cancel()


class ClaudeWorker(Worker):
    """`claude -p` with one JSON object per line in both directions."""

    silent = False  # the last answer came from a worker that never said it was ready

    def command(self):
        return ["-p", "--model", "haiku", "--effort", "low",
                "--system-prompt-file", PROMPT_FILE,
                "--setting-sources", "", "--strict-mcp-config", "--tools", "",
                "--disable-slash-commands", "--no-session-persistence",
                "--input-format", "stream-json", "--output-format", "stream-json",
                "--verbose"]

    def begin(self):
        self.send({"type": "control_request", "request_id": "ready", "request": {"subtype": "initialize"}})

    def ask(self, text, deadline):
        if self.warm() or self.silent:  # one that never says it is ready gets its question anyway
            self.can_ask.set()
        return super().ask(text, deadline)

    def question(self, text):
        return {"type": "user", "message": {"role": "user", "content": transcript(text)}}

    def understand(self, event):
        if event.get("type") == "control_response":
            self.is_ready()
        elif event.get("type") == "result":
            result = str(event.get("result") or "")
            if event.get("is_error"):
                self.failed(error_kind(result, "refused"), result)
            else:
                ClaudeWorker.silent = not self.said_ready
                self.answered(result)


CODEX_SETTINGS = """\
# Written by Open Mic, which uses Codex only to clean up text. Changes are overwritten.
web_search = "disabled"
include_environment_context = false
include_permissions_instructions = false
include_apps_instructions = false
[features]
shell_tool = false
unified_exec = false
multi_agent = false
hooks = false
apps = false
plugins = false
memories = false
view_image = false
image_generation = false
goals = false
browser_use = false
computer_use = false
tool_suggest = false
code_mode_host = false
workspace_dependencies = false
daemon_auto_start = false
collaboration_modes = false
model_catalog_in_context = false
model_catalog_lookup = false
sleep_tool = false
shell_snapshot = false
remote_plugin = false
daemon_updates = false
[skills.bundled]
enabled = false
"""
CODEX_DIR_LOCK = threading.Lock()


class CodexWorker(Worker):
    """`codex app-server`, which speaks JSON-RPC, with one conversation opened in advance.

    It gets its own settings folder. With the person's own one, every dictation
    would carry their instructions, skills and tools, which is slower, uses more
    of their limit and could change the text. Only the sign-in is shared.
    """

    def command(self):
        return ["app-server"]

    def environment(self):
        settings, login = os.path.join(CODEX_DIR, "config.toml"), os.path.join(CODEX_DIR, "auth.json")
        with CODEX_DIR_LOCK:  # two workers can start at the same moment
            os.makedirs(CODEX_DIR, mode=0o700, exist_ok=True)
            # Both files are made under another name first. A Codex that is starting never sees half of one.
            new = os.path.join(CODEX_DIR, f"new-{os.getpid()}")
            if os.path.lexists(new):
                os.remove(new)
            if read_file(settings) != CODEX_SETTINGS:
                with open(new, "w") as f:
                    f.write(CODEX_SETTINGS)
                os.replace(new, settings)
            # A link, so that a sign-in renewed here or by the person counts for both.
            if not os.path.islink(login) or os.readlink(login) != CODEX_LOGIN:
                os.symlink(CODEX_LOGIN, new)
                os.replace(new, login)
        return {"CODEX_HOME": CODEX_DIR}

    def begin(self):
        self.answer = ""
        self._call("initialize", clientInfo={"name": "open-mic", "title": "Open Mic", "version": VERSION},
                   capabilities={"experimentalApi": True, "requestAttestation": False})

    def _call(self, method, **params):
        self.send({"id": method, "method": method, "params": params})

    def question(self, text):
        return {"id": "turn/start", "method": "turn/start", "params": {
            "threadId": self.thread, "effort": "none",
            "input": [{"type": "text", "text": transcript(text), "text_elements": []}]}}

    def understand(self, event):
        method, params = event.get("method"), event.get("params") or {}
        if method is None:  # the reply to one of our calls, which has its name as id
            if "error" in event:
                self._refused(event["error"])
            elif event.get("id") == "initialize":
                self.send({"method": "initialized"})
                with open(PROMPT_FILE, encoding="utf-8") as f:
                    prompt = f.read()
                self._call("thread/start", model="gpt-6-luna", serviceTier="priority", baseInstructions=prompt,
                           ephemeral=True, approvalPolicy="never", sandbox="read-only")
            elif event.get("id") == "thread/start":
                self.thread = event["result"]["thread"]["id"]
                self.is_ready()
        elif method == "item/completed" and params["item"].get("type") == "agentMessage":
            self.answer = str(params["item"].get("text") or "")
        elif method == "error":
            self._refused(params.get("error"), params.get("willRetry"))
        elif method == "turn/completed":
            if params["turn"].get("status") == "completed":
                self.answered(self.answer)
            else:
                self._refused(params["turn"].get("error"))

    def _refused(self, error, will_retry=False):
        error = error if isinstance(error, dict) else {}
        message = str(error.get("message") or "no message")
        # codexErrorInfo is a name such as usageLimitExceeded, or an object with the name as its key.
        info = json.dumps(error.get("codexErrorInfo") or "")
        if "imitExceeded" in info or "429" in info:
            kind = "limit"
        elif "unauthorized" in info or "401" in info:
            kind = "signed-out"
        else:
            kind = error_kind(message, "refused")
        # Codex repairs a dropped connection by itself, and the deadline ends the wait if it cannot.
        if not will_retry or kind in LASTING:
            self.failed(kind, message)


def not_ready(worker):
    """Sorts the workers that said they are ready to the front. The rest stays in order."""
    return not worker.said_ready


class Pool:
    """Keeps `size` workers of one model started in advance.

    The lock is held only to move workers in and out. A worker is either idle
    or busy: check_out() takes it out of `idle` for good, so the background
    check can never replace or stop one that is answering.
    """

    def __init__(self, worker, saved, size):
        self.worker, self.saved, self.size = worker, saved, size
        self.name = os.path.basename(saved)
        self.lock = threading.Lock()
        self.idle = []     # those of the same readiness are oldest first
        self.busy = set()
        self.starting = 0  # background starts that will add to `idle`
        self.failures = 0  # failed starts in a row
        self.retry_at = 0  # no background start before this
        self.renew_at = 0  # from then on, only workers that started after it are used
        self.closed = False
        self.path = None

    def _start(self):
        try:
            path = find_command(self.saved)
            if path != self.path:
                self.path = path
                log("using", path)
            return self.worker(path)
        except OSError as e:
            kind = "missing" if os.path.exists(PROMPT_FILE) else "no-prompt"
            error = ModelError(kind, f"{e.strerror}: {e.filename}")
            self._back_off(error)
            raise error from None

    def _back_off(self, why):
        with self.lock:
            self.failures += 1
            wait = min(BACK_OFF_S * 2 ** min(self.failures - 1, 10), BACK_OFF_MAX_S)
            self.retry_at = now() + wait
        log(f"{self.name} did not start or ended early: {why}. Next background start in {wait} s")

    def _start_soon(self):
        with self.lock:
            self.failures = self.retry_at = 0

    def _add(self, replaces=None):
        """Start one worker into the pool. The caller has already counted it in `starting`."""
        worker = None
        try:
            worker = self._start()
            self._drop_unusable()  # a worker that expired during the start takes up a place
        except ModelError:
            pass  # logged by _back_off
        finally:
            with self.lock:
                self.starting -= 1
                if worker and not self.closed:
                    # Dictations may have taken or returned workers meanwhile.
                    workers, spare = self.idle + [worker], None
                    if replaces in workers and any(w.warm() for w in workers if w is not replaces):
                        spare = replaces
                    elif len(workers) > self.size:
                        spare = sorted(workers, key=not_ready)[-1]
                    self.idle = [w for w in workers if w is not spare]
                    worker = spare
        if worker:
            in_background(worker.stop)

    def fill(self, most=None):
        """Start workers until the pool is full, but no more than `most`."""
        for _ in range(most or self.size):
            with self.lock:
                if self.closed or now() < self.retry_at or len(self.idle) + self.starting >= self.size:
                    return
                self.starting += 1
            self._add()

    def _usable(self, worker):
        return worker.usable() and not worker.started < self.renew_at <= now()

    def _drop(self, workers):
        broken = [w for w in workers if not w.alive() or not w.outcome.empty()]
        if broken:
            self._back_off(broken[0].last_words())
        for worker in workers:
            in_background(worker.stop)

    def _drop_unusable(self):
        with self.lock:
            unusable = [w for w in self.idle if not self._usable(w)]
            self.idle = [w for w in self.idle if w not in unusable]
            if any(w.age() > SETTLED_S for w in self.idle):
                self.failures = 0
        self._drop(unusable)

    def check(self):
        """Replace at most one idle worker, and only while the other is warm. On a busy Mac a start can take
        longer than the time between two checks."""
        self._drop_unusable()
        with self.lock:
            full = len(self.idle) + self.starting >= self.size
            aging = next((w for w in self.idle if w.age() > REFRESH_AFTER_S), None)
            others_warm = not self.starting and all(w.warm() for w in self.idle if w is not aging)
            refresh = full and aging and others_warm and now() >= self.retry_at and not self.closed
            if refresh:
                self.starting += 1
        if refresh:
            self._add(replaces=aging)
        else:
            self.fill(1)

    def warm(self):
        """Is a worker ready to answer at once?"""
        with self.lock:
            return any(w.warm() and self._usable(w) for w in self.idle)

    def check_out(self):
        """A worker for one dictation: a ready one, or else the oldest, or else a new one."""
        worker, unusable = None, []
        with self.lock:
            self.idle.sort(key=not_ready)  # one that hangs while starting must not keep a ready one waiting
            while self.idle and not worker:
                candidate = self.idle.pop(0)
                if self._usable(candidate):
                    worker = candidate
                    self.busy.add(worker)
                else:
                    unusable.append(candidate)
        self._drop(unusable)
        if worker:
            return worker
        worker = self._start()
        with self.lock:
            if not self.closed:
                self.busy.add(worker)
                return worker
        worker.stop(at_once=True)
        raise ModelError("exited", "the service is stopping")

    def retire(self, worker, at_once=False):
        """Stop a checked-out worker and start its replacement, in the background."""
        with self.lock:
            self.busy.discard(worker)
        in_background(worker.stop, at_once)
        in_background(self.fill)

    def _give_back(self, worker):
        """Keep a worker that was still starting. It never got the dictation, so it can answer the next one.
        Stopping it instead would mean that a slow start never ends while the person keeps dictating."""
        with self.lock:
            self.busy.discard(worker)
            if not self.closed:
                self.idle = sorted([worker] + self.idle, key=not_ready)
                worker = self.idle.pop() if len(self.idle) > self.size else None
        if worker:
            in_background(worker.stop)
        in_background(self.fill)

    def _renew(self, error, worker):
        """After "signed out": a command may read the sign-in only when it starts, so when the
        model is asked again, the worker has to be newer. A failure of an old worker says little
        about now, so new ones are made and asked at once. Otherwise they start shortly before
        the pause ends."""
        error.outdated = worker.age() > RECHECK_S
        self.renew_at = now() if error.outdated else now() + 0.8 * RECHECK_S
        in_background(self._drop_unusable)

    def clean(self, text, deadline, accept):
        """The model's answer after accept() has checked it, or ModelError."""
        self._start_soon()
        worker = self.check_out()
        try:
            answer = accept(worker.ask(text, deadline))
        except Exception as e:
            kind = getattr(e, "kind", None)
            if kind == "starting":
                self._give_back(worker)
                raise
            if kind == "exited":
                self._back_off(e)
            if kind == "signed-out":
                self._renew(e, worker)
            self.retire(worker, at_once=True)
            raise
        self._start_soon()
        self.retire(worker)
        return answer

    def close(self):
        with self.lock:
            self.closed = True
            workers = self.idle + list(self.busy)
            self.idle = []
        for worker in workers:
            worker.stop(at_once=True)


def is_long(text):
    return len(text.split()) > LONG_WORDS


class Record:
    """What the last failures of a model say about the next dictation."""

    def __init__(self):
        self.failures = 0       # in a row, that say the model does not work now
        self.retry_at = 0       # not asked before this
        self.trouble_until = 0  # not relied on alone before this

    def worked(self):  # recent trouble stays: a model that is late now and then also answers in time
        self.failures = self.retry_at = 0

    def failed(self, kind, outdated):
        if kind in LASTING:
            self.failures = 0
            self.retry_at = now() + (0 if outdated else RECHECK_S)
            return
        self.trouble_until = now() + TROUBLE_S  # the next failure may come too late to ask the other model
        if kind != "unusable":  # that is about this dictation, the model does answer
            # It may pass at once, or be an outage in which every try costs the person time.
            self.failures += 1
            pause = min(PAUSE_S * 2 ** min(self.failures - 2, 10), RECHECK_S) if self.failures > 1 else 0
            self.retry_at = now() + pause


class Model:
    """A pool of workers and what is known about their last failures."""

    def __init__(self, name, worker, saved, size):
        self.name = name
        self.pool = Pool(worker, saved, size)
        self.lock = threading.Lock()
        self.down = None  # kind of the failure since the last good answer
        self.misses = 0   # dictations in a row without a good answer, for any reason
        self.short, self.long = Record(), Record()  # for dictations of that length

    def _record(self, text):
        return self.long if is_long(text) else self.short

    def may_be_asked(self, text):
        return now() >= self._record(text).retry_at

    def healthy(self, text):
        """Expected to answer in time, so that no other model has to be asked."""
        return self.down is None and now() >= self._record(text).trouble_until and self.pool.warm()

    def clean(self, text, deadline, accept):
        try:
            answer = self.pool.clean(text, deadline, accept)
        except Exception as e:
            self._failed(e, text)
            raise
        with self.lock:
            self.down, self.misses = None, 0
            self.short.worked()
            self.long.worked()
        return answer

    def _failed(self, error, text):
        kind = getattr(error, "kind", "unusable")
        with self.lock:
            self.misses += 1
            if kind == "starting":  # this tells nothing about a warm worker, so the model is not paused
                self.down = self.down or kind
                return
            self.down = kind  # makes the next dictation ask every model, until one good answer
            self.long.failed(kind, getattr(error, "outdated", False))
            if kind != "timeout" or not is_long(text):  # a short one might have been in time
                self.short.failed(kind, getattr(error, "outdated", False))


def as_sentence(text):
    return text[0].upper() + text[1:] + "."


class Notices:
    """Tells the person when cleanup gets worse for longer than a dictation or two."""

    def __init__(self):
        self.lock = threading.Lock()
        self.misses = 0           # dictations in a row that no model cleaned
        self.told_basic = set()   # what was said since a model last cleaned a dictation
        self.told_backup = set()  # and since Claude last did
        self.last = None

    def cleaned(self, by):
        with self.lock:
            self.misses = 0
            self.told_basic.clear()
            if by is CLAUDE:
                self.told_backup.clear()
        kind = CLAUDE.down
        if by is not CLAUDE and (kind in LASTING or (kind and CLAUDE.misses >= TELL_AFTER)):
            self._tell(as_sentence(reason(kind, CLAUDE.name))
                       + f" {by.name} cleans up your dictations until that is fixed.", self.told_backup)

    def missed(self, kind):
        with self.lock:
            self.misses += 1
            often = self.misses >= TELL_AFTER
        kind = CLAUDE.down or kind
        backup = CODEX.down if CODEX else None
        if often or (kind in LASTING and (not CODEX or backup in LASTING)):
            message = as_sentence(f"dictations get only basic cleanup for now: {reason(kind, CLAUDE.name)}")
            if backup in LASTING and backup != "no-prompt":  # that one is the same for both
                message += " " + as_sentence(reason(backup, CODEX.name))
            self._tell(message, self.told_basic)

    def _tell(self, message, told):
        with self.lock:
            if message in told or (self.last is not None and now() - self.last < NOTICE_EVERY_S):
                return
            told.add(message)
            self.last = now()
        in_background(notify, message)


def notify(message):
    if NOTIFIER == "off":
        return
    script = ["on run argv", 'display notification (item 1 of argv) with title "Open Mic"', "end run"]
    try:
        subprocess.run([NOTIFIER] + [part for line in script for part in ("-e", line)] + [message],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        log("notification not shown:", type(e).__name__)


# Two of each, because a worker answers once and a new Codex is slow for its first 2 s.
CLAUDE = Model("Claude", ClaudeWorker, CLAUDE_COMMAND, 2)
CODEX = None if CODEX_COMMAND == "off" else Model("Codex", CodexWorker, CODEX_COMMAND, 2)
MODELS = [m for m in (CLAUDE, CODEX) if m]
NOTICES = Notices()


# The commands of cleanup-prompt.txt that take words back. The second group is also used to ask
# somebody for something, as in "open the file and delete that".
TAKE_BACK, MAY_ASK = r"scratch|strike|scrap|never ?mind", r"cut|delete|remove|forget"
ENDS = r"(?:,? (?:please|thanks|thank you))?[\s.,!…]*$"
CUT_AT_THE_END = re.compile(rf"(?i)\b(?:(?:{TAKE_BACK}|erase|undo|(?<!\band )(?<!\bso )(?:{MAY_ASK})) that|(?:i )?take that back"
                            rf"|(?P<last>(?:{TAKE_BACK}|(?<!\band )(?<!\bso )(?:{MAY_ASK}|erase)) (?:(?:the|that) )?(?:last|previous) "
                            rf"(?:(?P<two>two) )?(?:sentence|line|thing)s?(?: i said)?)){ENDS}")
# Said in front of a command and taken back with it, also another command.
LEAD_AT_THE_END = re.compile(r"(?i)\b(?:no|oh|wait|okay|ok|actually|sorry|yeah|alright|well|oops|so|and|but|"
                             rf"hang on|hold on|you know what|(?:{TAKE_BACK}|{MAY_ASK}) that)[\s.,!…-]*$")


def takes_everything_back(text):
    """Is "scratch that" the last thing said, after a pause and with at most one sentence before it?
    Not in "Can you delete that?" or "Please remove that.", which ask somebody to do it."""
    command = CUT_AT_THE_END.search(text)
    if not command:
        return False
    before = said = text[:command.start()].rstrip()
    lead = LEAD_AT_THE_END.search(said[-40:])
    while lead:
        said = said[:-len(lead.group())].rstrip()
        lead = LEAD_AT_THE_END.search(said[-40:])
    paused = said != before or not said or not said[-1].isalnum()
    # Alone it asks the reader, and so it does after "Proofread my draft."
    if command.group("last") and (not said or cleanup_rules.is_said_to_the_reader(text, command.start())):
        return False
    # "He told me: delete that." reports a command.
    if not paused or said.endswith(":"):
        return False
    # A command takes back one sentence, not several.
    before = [part for part in sentences(said) if not cleanup_rules.ONLY_LEAD_WORDS.fullmatch(part.strip(" .,!?…"))]
    while before and cleanup_rules.is_aside(before[-1]):
        before.pop()
    return len(before) <= (2 if command.group("two") else 1)


ANY_CUT = re.compile("|".join(p.pattern.replace("(?i)", "") for p in (cleanup_rules.CUT_THE_LAST, cleanup_rules.UNDO_THAT))
                     + rf"|\b(?:never ?mind(?: that| the last)?|(?:{TAKE_BACK}|{MAY_ASK}) that)\b"
                     + r"(?:(?<= that) (?:sentence|line|part|bit|word|paragraph|thing|one|point|item)\b)?", re.I)
SEVERAL = {"two": 2, "couple": 2, "three": 3, "few": 3, "four": 4, "five": 5, "six": 6}
# "Never mind the video and send it": the thing ends where the next clause starts.
NEVER_MIND_THE = re.compile(r"(?i)never ?mind ((?!(?:that|this|it|(?:the )?last)\b)(?P<the>(?:the|about|my|your|our|his|her|their) )?"
                            r"(?:(?!\b(?:and|but|so|because|then|please|let's|i|we|you|he|she|it|they)\b)[^,.;:!?])*)")
# "Never mind what the landlord says", but "Never mind what I said"
NEVER_MIND_WHAT = re.compile(r"(?i)never ?mind (?:what|who|how|why|where|when|if|whether)\b(?! i\b| i've\b)")
# "Never mind the second one": about something said before, in other words.
POINTS_BACK = re.compile(r"(?i)\b(?:ones?|parts?|bits?|things?|sentences?|lines?|rest|others?)\b")
# Words that do not show which sentence they come from: fillers, grammar, units
# and what people say while they correct themselves ("On second thought", "Let me start over").
NOT_TELLING = set("""
no oh wait okay ok actually sorry yeah yes alright right well oops hmm um uh so and but then now just like really
basically literally you know i mean hang on hold what the a an it is that to in at are was were be been he she we
they them him her me my your his our their this these those of for with by from as if or not do does did will would
can could have has had s t m re ll ve d there here number half past quarter some any
percent bucks dollars point dollar cents euro euros pound pounds o clock kilo kilos kilogram kilograms degrees am pm
let start over again think rephrase where saying thing thought changed mind wrong mistake guess forget go
""".split())


def sentences(text):
    """The sentences, split where the rules see a full stop ("Dr. Chen" is one)."""
    parts, start = [], 0
    for m in re.finditer(r"(?<=[.!?…])\s+|\n+", text):
        if text[m.start() - 1] == ".":
            kind = cleanup_rules._full_stop(text, m.start() - 1)
            if kind == "no" or kind == "maybe" and text[m.end():m.end() + 1].islower():
                continue  # "Dr. Chen"
        parts.append(text[start:m.start()])
        start = m.end()
    return [p for p in parts + [text[start:]] if p.strip()]


VALUES = dict(cleanup_rules.NUMBERS, zero=0, noon=12, midnight=12, dozen=12)
VALUES.update((word, 13 + i) for i, word in enumerate("thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()))
VALUES.update((word, 20 + 10 * i) for i, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split()))
VALUES.update({re.sub("y$", "ie", word) + "th": value for word, value in VALUES.items() if value > 3 and word not in ("noon", "dozen")},
              first=1, second=2, third=3, fifth=5, eighth=8, ninth=9, twelfth=12)
TIMES = {"hundred": 100, "thousand": 1000, "million": 1000000}
HOURS = "|".join(list(cleanup_rules.NUMBERS) + [r"\d+"])
A_NUMBER = "|".join(list(VALUES) + [r"\d+"])
SAME_WORDS = ((r"(?<=\d)k\b", " thousand"), (r"\b(\d{1,3}) ?[-–] ?(\d{1,3})\b(?![-–]?\d)", r"\1 to \2"),
              (r"\b(\d{4}) ?[-–] ?(\d{4})\b(?![-–]?\d)", r"\1 to \2"),  # but not "555-1234"
              (rf"(?<=[a-z]) oh (?=(?:{A_NUMBER})\b)", " zero "),
              (rf"\b(?:dollars?|euros?|pounds?|bucks) (?:and )?(?=(?:{A_NUMBER})\b)", ""),  # "twelve dollars and fifty cents"
              (r"[’`]", "'"), (r"(?<=\d),(?=\d{3}\b)", ""), (r"(?<=\d):00\b", ""), (r"\bcannot\b", "can not"),
              (r"\bcan't\b", "can not"), (r"\bwon't\b", "will not"), (r"n't\b", " not"), (r"\bdunno\b", "do not know"),
              (r"\bgonna\b", "going to"), (r"\bwanna\b", "want to"), (r"\bgotta\b", "got to"),
              (r"\bmake (?:it|that) (?=\w)", ""),  # "scratch that, make it sixty"
              (rf"\bhalf past ({HOURS})\b", r"\1 thirty"), (rf"\b(?:a )?quarter past ({HOURS})\b", r"\1 fifteen"),
              (r"\ba (?=hundred|thousand|million|dozen)", "one "), (r"\bone dozen\b", "dozen"),
              (r"(?<=\d)(?:st|nd|rd|th)\b", ""),
              (r"([$€£]\d+)\.(?=\d\d\b)", r"\1 "), (r"\b(\d+)\.(?=\d\d (?:dollar|euro|pound|buck))", r"\1 "),
              (rf"\b({A_NUMBER}) and a half\b", r"\1 point five"), (r"\ban? (\w+) and a half\b", r"one point five \1"),
              *((rf"(?<=\d) ?{short}\b", f" {word}") for short, word in (
                  ("gb", "gigabytes"), ("mb", "megabytes"), ("kb", "kilobytes"), ("tb", "terabytes"), ("mg", "milligrams"),
                  ("ml", "milliliters"), ("kg", "kilograms"), ("km", "kilometers"), ("cm", "centimeters"), ("mm", "millimeters"),
                  ("lbs?", "pounds"), ("oz", "ounces"))),
              (rf"\b({A_NUMBER}) (?:o'clock )?in the morning\b", r"\1 am"),
              (rf"\b({A_NUMBER}) (?:o'clock )?(?:in the (?:afternoon|evening)|at night)\b", r"\1 pm"),
              (r"(?<=met)res?\b", "ers"), (r"(?<=lit)res?\b", "ers"),
              (r"(?<=\d)\.(?=\d)", " point "), (r"(?<![\w-])[-−](?=\d)", "minus "))


def stem(word):
    """"order", "orders" and "ordered" are the same word here, "Joanna" and "Joanne" are not."""
    return re.sub(r"(?:ing|ed|es|e|s|d)$", "", word) if len(word) > 4 else word


def compared_words(text):
    """The words of a text in the form in which the dictation and the answer are compared. Numbers are digits:
    "four hundred" and "400" are the same, and so are "nineteen ninety eight" and "1998"."""
    text = text.lower()
    for pattern, replacement in SAME_WORDS:
        text = re.sub(pattern, replacement, text)
    text = re.sub(rf"\b(?:a )?quarter to ({HOURS})\b",
                  lambda m: f"{int(VALUES.get(m.group(1)) or m.group(1)) - 1 or 12} forty five", text)
    # total: the number so far, last: its last part, typed: its digits if it was written with digits, as in "20:05"
    words, total, last, typed, digits = [], None, None, "", ""
    for token in re.findall(r"\d+|[^\W\d_]+|[.,;!?](?=\s)", text) + [""]:
        value = int(token[:15]) if token.isdecimal() else 0 if token == "oh" and total is not None else VALUES.get(token)
        if token in TIMES and total is not None:
            total = total // 1000 * 1000 + total % 1000 * 100 if token == "hundred" else total * TIMES[token]
            last, typed = TIMES[token], ""
        elif value is not None and total is not None and 0 < value < 10 and last in range(20, 100, 10) and not token.isdigit():
            total, last, typed = total + value, value, ""  # "twenty five"
        elif value is not None and total is not None and last in TIMES.values() and value < last:
            total, last, typed = total + value, value, ""  # "four hundred twenty"
        elif token == "point" and total is not None:  # "two point five" and "2.5"
            digits += (typed or str(total)) + "."
            total = last = None
        elif not (token == "and" and last in TIMES.values()):
            if total is not None:
                digits += typed or str(total)
            total = last = value
            typed = token if token.isdigit() else ""
            if value is None:
                if digits:  # numbers in a row count as one, "three thirty" and "3:30"
                    words.append(digits)
                    digits = ""
                if token.isalnum():
                    words.append(stem(token))
    return words


SHORT_NOT_TELLING = {stem(word) for word in NOT_TELLING}


def weight(word):
    """How much a word shows about where it comes from: little, much, or most for a number."""
    return 1 if word in SHORT_NOT_TELLING else 8 if word[0].isdigit() else 6


def telling_words(text):
    """The words and numbers that show which sentence they come from."""
    return {word for word in compared_words(text) if weight(word) > 1}


# What still belongs to the command: "please", "I just said", "because it's wrong", "the one about the lamp".
OF_THE_COMMAND = re.compile(r"(?i)^[\s,]*(?:(?:that )?(?:i|you) (?:just |have )?(?:said|dictated|recorded|wrote|mentioned)\b[\s,]*)?"
                            r"(?:from the record\b[\s,]*)?"
                            r"(?:(?:because|since) (?:it|that)(?:'s| is| was| sounds?)(?: (?!and\b|but\b|so\b|then\b)[\w']+){1,4}(?=[.!?]|$))?"
                            r"(?:(?:i mean )?the one (?:about|with|where|on)(?: (?!and\b|but\b|so\b|then\b)[\w']+){1,6}(?=[.!?]|$))?"
                            r"(?:(?:please|thanks|thank you)(?: (?:very much|so much|a lot))?\s*(?:[.!?…]|$))?")
# "Wrong month." and "Not Rome." after a sentence about Rome are about the words before them.
SHORT_REMARK = re.compile(rf"(?i)(?:(?:{cleanup_rules.LEAD_WORDS})[\s,]+)*(?:(?:the )?wrong [\w'-]+|not (?P<not>[\w'-]+))")
THAT_IS = re.compile(r"(?i)(?:(?:that|this)(?:'s| is| was| isn't| wasn't| sounds?| seems?| looks?| feels?| reads?| came out| doesn't| didn't)"
                     r"|wrong|not (?:what|how|the|that|this|quite|really|right|true|it))\b(?:\W+\w+){0,9}$")  # "That's an old figure."
# These may be: "Too formal.", "Bad idea.", "Not relevant."
MAY_BE_A_REMARK = re.compile(rf"(?i)(?:(?:{cleanup_rules.LEAD_WORDS}|wow|hmm)[\s,]+)*(?:(?:too|not|bad|terrible)\b"
                             r"(?: [\w']+){0,2}|(?:what (?:am|was|did) i|what an?|damn|nope|forget it|no,)(?: [\w']+){0,3}|no|what)")
# "Let me start over." says nothing that shows what it is about, but "I can't do it." is part of the text.
ABOUT_SPEAKING = re.compile(r"(?i)\b(?:let me|start|over|again|think|thought|rephrase|saying|say|said|mean|meant|changed|mind|wrong|"
                            r"mistake|guess|forget|right)\b")
# "Two, feed the dog.": the number is not part of the item.
ITEM_NUMBER = re.compile(rf"(?i)\s*(?:(?:number )?(?:{A_NUMBER})[,.:)]|[-*•])\s+(?=\S)")
CORRECTS = re.compile(r"(?i)\b(?:no|sorry|i mean|i meant|actually|wait|rather|correction|instead|make (?:it|that))\b")


# "Let's just scratch that.": these words are part of the command.
LEADS_TO_IT = re.compile(rf"(?i)[\s,]*(?:(?:{cleanup_rules.LEAD_WORDS}|eh|ah|ugh|hm+|nah|nope|let's|let me|let us|maybe|just|please|can we|could we|we can|we should|"
                         r"i think we should|i(?:'d| would) like to|i want to|i(?:'ll| will)|go ahead and|and|then)[\s,]*)+")
IS_ABOUT_IT = re.compile(r"(?i)\b(?:it|that|this|one|i|i'm|i'll|i've|me|my)\b")
JUDGES = re.compile(r"(?i)\b(?:too|not|no|wrong|never)\b|n't\b")


# "I told him never mind", "People forget that.", "The judge will strike that.": nothing is taken back.
REPORTS_IT = re.compile(r"(?i)(?:\b(?:to|will|would|people|they|he|she|you|everyone|everybody|nobody|always|often|never|must|had|have|has|not|cannot|\w+n't)\s*$"
                        r"|\b(?:told|tell|tells|said|says|say|asked|wrote|answered|replied)(?: (?!that\b)[\w'-]+)?[\s,:]*$)")


def kind_of_remark(part, before, whole=True, after=""):
    """Is this about the words before it, so that a command reaches past it: "yes", "no" or "maybe"?
    `after` is what follows the command."""
    said = part.strip(" .,!?…")
    if not whole and LEADS_TO_IT.fullmatch(part):
        return "yes"
    if cleanup_rules.NOT_TO_WRITE.match(said):
        return "yes"
    if whole and cleanup_rules.says_again(part, after):
        return "no"  # "I'd say we cache it. Scratch that. I'd say we load it first."
    kind = kind_by_words(part, before, said, whole)
    again = cleanup_rules.says_again(before, after) and not cleanup_rules.says_again(part, after)
    if again and whole and (kind == "maybe" or IS_ABOUT_IT.search(part) or len(said.split()) < 3
                            or before.lower().split()[:3] == after.lower().split()[:3]):
        return "yes"  # "The wedding is in Lisbon. I got that mixed up. Scratch that. The wedding is in Porto."
    if (kind == "maybe" and whole and THAT_IS.match(said) and not JUDGES.search(said) and not ABOUT_SPEAKING.search(said)
            and not telling_words(part) & ABOUT_WORDS and len(telling_words(part)) > 1):
        return "no"  # "That was his third surgery."
    return kind


# "Scratch that, dumb question.", "Cut that, that sounds rude.", "Delete that, not relevant."
JUDGING = "|".join(sorted(cleanup_rules.REMARKS_ON_WORDS - {"start", "over", "try", "moment", "minute", "second", "sec"})) + (
    "|relevant|irrelevant|important|needed|necessary|formal|informal|long|short|vague|blunt|aggressive|negative|personal|confusing|"
    "unclear|redundant|obvious|cheesy|pushy|desperate|blame|excuses|complaining|emotional|direct|strong|polite|childish|repetitive|"
    "private|confidential|secret|nice|fair|accurate|kind|professional|appropriate|dramatic|outdated|angry|technical|detailed|much|problem|point")
ABOUT_THE_WORDS = re.compile(
    rf"(?i)(?:(?:a |that's a |that was a )?(?:dumb|stupid|silly|bad|terrible|wrong|poor) \w+|long story|never mind|too (?:{JUDGING})"
    r"|(?:not|no longer) (?:relevant|important|needed|necessary|true|right|correct|interesting|helpful)|no need(?: to (?!be\b)[\w']+(?: [\w']+){0,5})?"
    r"|let me (?:rephrase|reword|restart|redo|start (?:over|again)|try again|say (?:that|it|this) (?:again|differently|better)|put (?:that|it) differently)"
    r"(?: (?:that|it|this))?"
    r"|(?:that|this) (?:just |only )?(?:sounds?|sounded|reads|came out)(?: [\w']+){1,6}"
    r"|(?:no,? )?(?:i|we) (?:can't|cannot|shouldn't|won't) (?:write|say|send|put) (?:that|this|it)|no,? (?:i'm|we're|it's|he's|she's|they're|that's) not"
    r"|(?:that|this) (?:not|isn't|wasn't) it|(?:that|this)'s not it"
    rf"|(?:it|i) (?:just |only )?(?:sounds?|sounded|looks?|looked) (?:[\w']+ ){{0,4}}(?:{JUDGING})"
    r"|(?:that|this)(?: just| only)?(?:'s| is| was| looks?| feels?| seems?| hides?| makes?| isn't| wasn't| doesn't)(?: [\w']+){0,5}"
    rf" (?:{JUDGING})(?: [\w']+){{0,2}}|(?:i|it) sound(?:s|ed)?(?: [\w']+){1,6}|i'm not sure(?: (?:about|of) (?:that|this|it)| yet)*)")


def is_about_the_words(part, before):
    """Is what follows a command only about the words that go, as in "Cut that, that sounds rude."? It may go too.
    Everything else must stay, a reason too: "it's closed" after "The office is open" is news."""
    said = part.strip(" .,!?…")
    if part.rstrip().endswith("?") or CORRECTS.match(said):
        return False
    if cleanup_rules.NOT_TO_WRITE.match(said) or cleanup_rules.is_aside(said):
        return True
    new = [word for word in re.findall(r"[\w']+", said)[1:] if word[0].isupper() and word.split("'")[0] != "I"]
    return (bool(ABOUT_THE_WORDS.fullmatch(said)) and not new and not any(word[0].isdigit() and word != "1" for word in compared_words(said))
            and not says_the_opposite(said, before))


def says_the_opposite(said, before):
    """"That's not Ben" after "Ben is coming"."""
    return bool(re.search(r"(?i)\bnot\b|n't\b", said)) and bool(telling_words(said) & telling_words(before))


NEGATIONS = {"not", "no", "never", "without", "nobody", "nothing", "none"}


def is_a_sentence(text):
    """Can it stand alone? "He'll call back" can, and "the blue one" or "it's on Tuesday" may only replace a part."""
    return cleanup_rules.full_clause(text) or bool(re.match(r"(?i)[\s,]*(?:he|she|they|there(?:'s|’s| is| are))\b(?! and\b)", text))


def only_its_last_clause_went(text, answer):
    """"The sofa arrived and the lamp is broken": may be only the lamp is taken back. Not so in "blue tiles and a grey sink"."""
    first, _, last = re.sub(r"(?i),? (?:and|but|so) ", "\n", text.lower()).rpartition("\n")
    return bool(first) and cleanup_rules.has_verb(re.findall(r"[\w']+", last)) and not (
        telling_words(first) - answer or (telling_words(last) - telling_words(first)) & answer)


def is_repaired(unit, new, answer):
    """Is the sentence in the answer with the new words exactly where the old ones were? "Pain in the left knee
    since Monday, scratch that, right knee" gives "Pain in the right knee since Monday". Returns the words that went, or None if it is not."""
    old = unit.words
    fresh = compared_words(re.sub(rf"(?i)^[\s,]*(?:(?:{cleanup_rules.LEAD_WORDS}|just|so|and|but)\b[\s,]*)+", "", new.text))
    if len(fresh) < 1 or not {word for word in fresh if weight(word) > 1}:
        return None
    whole = is_a_sentence(new.text)
    one = bool(ONE.search(new.text)) and fresh[-1] == "1" and len(fresh) > 1
    if one and not any(answer[i:i + len(fresh)] == fresh for i in range(len(answer))):
        fresh.pop()  # "the black jacket, scratch that, the brown one": "the brown jacket"
    else:
        one = False
    places = same_places(old, fresh)
    for at in range(1, len(answer) - len(fresh) + 1):
        if answer[at:at + len(fresh)] != fresh:
            continue
        for start in range(1, min(at, len(old)) + 1):  # old[:start] stands right before the new words
            lead = 0
            while lead < start and answer[at - start + lead:at] != old[lead:start]:
                lead += 1
            if not start - lead or any(weight(word) > 1 or word in NEGATIONS for word in old[:lead]):
                continue
            rest = answer[at + len(fresh):]
            for end in range(start + 1, len(old) + 1):
                gone, kept = old[start:end], old[end:]
                telling = {word for word in gone if weight(word) > 1}
                lost = set(gone) - set(fresh)
                adds = not lost and len(fresh) > len(gone)  # "on Tuesday, scratch that, Tuesday morning"
                if not lost and not adds or kept and rest[:len(kept)] != kept:
                    continue
                if (sum(word[0].isdigit() for word in gone) > sum(word[0].isdigit() for word in fresh)
                        and sum(weight(word) > 1 for word in fresh) < 3):
                    continue  # "300" cannot stand for "500 to savings and 200 to checking"
                if whole:
                    fits = not kept and gone[:2] == fresh[:2]  # "I should move them to the shed", "to the wall"
                else:
                    # "Pain in the left knee since Monday": more than the new words replace may not go.
                    # A number stands for the last number: "500 to savings and 200 to checking, scratch that, 300".
                    fits = (bool(telling & set(fresh)) or fresh[0][0].isdigit() and gone[0][0].isdigit() and not any(word[0].isdigit() for word in kept)
                            or one and gone[0] == fresh[0] and len(gone) == len(fresh)
                            or bool(places) and start == places[-1] and len(telling) <= max(1, sum(weight(word) > 1 for word in fresh))
                            if kept else len(telling - set(fresh)) <= max(1, len(set(new.telling) - set(old))))
                if fits:
                    return lost
    return None


WEEKDAYS = {stem(day) for day in """monday tuesday wednesday thursday friday saturday sunday tomorrow today tonight yesterday
january february march april may june july august september october november december""".split()}
PLACE_WORDS = {stem(word) for word in """to by for with at on in from until before after under behind above below near into onto inside
outside between beside""".split()}


def has_number(words):
    """Is one of the words a number?"""
    return any(word[0].isdigit() for word in words)


def same_places(old, fresh):
    """Where the old sentence has a phrase like the new one: "for four" for "for five", and not "at seven"."""
    return [i for i, word in enumerate(old[:-1]) if word == fresh[0] and word in PLACE_WORDS
            and has_number(old[i + 1:i + 3]) == has_number(fresh[1:3])]


def replaced_too_early(unit, new, answer, others):
    """"Lunch on Monday and dinner on Tuesday, scratch that, Wednesday" means the dinner: did the lunch move instead?"""
    old, fresh = unit.words, [word for word in new.words if word not in ("so", "and", "but", "just")]
    if not fresh or cleanup_rules.full_clause(new.text):
        return False

    def stayed(word):
        return answer.count(word) > others[word]

    days = [word for word in old if word in WEEKDAYS]
    if len(set(days)) > 1 and set(fresh) & WEEKDAYS and days[-1] not in fresh and stayed(days[-1]):
        return True
    names = names_in(unit.text)
    if len(names) > 1 and set(new.telling) == set(names_in(new.text)) and stayed(names[-1]) and not all(map(stayed, names[:-1])):
        return True  # "Alice reviews the backend and Omar the frontend, scratch that, Lena."
    if len(fresh) > 1 and old.count(fresh[-1]) > 1:  # "the left pin and the right pin, scratch that, the middle pin"
        last = len(old) - 1 - old[::-1].index(fresh[-1])
        if old[last - 1] != fresh[-2] and any(answer[i:i + 2] == old[last - 1:last + 1] for i in range(len(answer))):
            return True
    names = names_in(unit.text) + names_in(new.text)
    if len(old) <= 40 and len(fresh) <= 12:
        before = " " + " ".join(main_words(answer)) + " "
        named = frozenset(names)
        fits = []
        for start in range(len(old)):
            for end in range(start + 1, len(old) + 1):
                gone, now = main_words(old[start:end]), " ".join(main_words(old[:start] + fresh + old[end:]))
                if main_words(old[:start]) and gone and main_words(fresh) and f" {now} " in before:
                    rest = main_words(old[end:])
                    fits.append(may_go(old, start, end, fresh, False, named) or not rest and not drops_an_item(old[start:end], new.words) and not any(f" {now} {word} " in before for word in gone))
        if fits and not any(fits):
            return True  # "Buy apples and pears, scratch that, plums."
    places = same_places(old, fresh)
    if not places and fresh[0] in PLACE_WORDS:  # "in the fridge and in the drawer, scratch that, on the shelf"
        places = [i for i, word in enumerate(old[:-1]) if word in PLACE_WORDS and has_number(old[i + 1:i + 3]) == has_number(fresh[1:3])]
        places = places if len(places) > 1 else []
    if not places:
        return False
    last = old[places[-1]:places[-1] + (2 if has_number(old[places[-1] + 1:places[-1] + 2]) else 3)]  # "to finn"
    return last != fresh[:len(last)] and any(stayed(word) for word in last if weight(word) > 1) and any(
        answer[i:i + len(last)] == last for i in range(len(answer)))


def names_in(text):
    """The words with a capital, also the first one when there are others."""
    names = [stem(word.lower()) for word in re.findall(r"\b[A-Z][a-z]+\b", text)]
    return [word for word in names if weight(word) > 1 and word not in WEEKDAYS and word not in cleanup_rules.IMPERATIVES]


BROKEN_OFF = re.compile(r"(?i)\b(?:can|could|will|would|should) (?:you|we|i)\b")  # "Also, could you, no, scratch that."


def kind_by_words(part, before, said, whole):
    broken_off = not whole and BROKEN_OFF.search(part)
    remark = SHORT_REMARK.fullmatch(said)
    if re.match(r"(?i)(?:that|too|no|i|we)\b(?!.*\b(?:much|long|short)$)", said) and is_about_the_words(part, before):
        return "yes"  # "That's too negative, cut that."
    if (cleanup_rules.is_aside(part) or cleanup_rules.ONLY_LEAD_WORDS.fullmatch(said)
            or remark and (not remark.group("not") or remark.group("not").lower() in re.findall(r"[\w'-]+", before.lower()))):
        return "yes"
    if not telling_words(part):
        return "maybe" if not whole and not broken_off or any(p.match(said) for p in (THAT_IS, MAY_BE_A_REMARK)) or ABOUT_SPEAKING.search(part) else "no"
    if (cleanup_rules.may_be_aside(part) and len(telling_words(part) - ABOUT_WORDS) < 2 or not part.rstrip().endswith("?")
            and (THAT_IS.match(said) or MAY_BE_A_REMARK.fullmatch(said)) or not whole and not broken_off and len(telling_words(part)) < 2):
        return "maybe"
    return "no"


ABOUT_WORDS = {stem(word) for word in cleanup_rules.REMARKS_ON_WORDS | {"sounds", "right", "said"}}


class Unit:
    """A sentence of the dictation, or the part of one that a command in it leaves."""

    def __init__(self, text, whole=True):
        self.text, self.whole = text, whole
        self.words = compared_words(ITEM_NUMBER.sub("", text, count=1) if ITEM_NUMBER.match(text) else text)
        self.telling = [word for word in self.words if weight(word) > 1]
        self.optional = not self.telling and bool(cleanup_rules.ONLY_LEAD_WORDS.fullmatch(text.strip(" .,!?…")) or cleanup_rules.is_aside(text)
                                                  or not whole)
        # Is it in the answer, more than half of it, with everything that it tells, and word for word?
        self.kept = self.mostly = self.intact = self.verbatim = False
        self.reason = False  # why the words before a command go
        self.new = 0  # telling words in its place that nobody said
        self.complete = False  # nothing of it is missing that a cleanup would leave


# A cleanup may leave these out.
MAY_BE_DROPPED = {stem(word) for word in """also too maybe quite still please very pretty kind sort again already anyway even bit little lot
guys thing things thanks great good yep nope perhaps probably though then basically literally honestly actually obviously definitely totally
following follow want need use people think fine got get till until""".split()}
# "5 mg, no wait, 10 mg", "Monday, I mean Tuesday"
MARKER = re.compile(r"(?i)(?:(?:^|[,;.–—]\s*|\s-+\s)(?:(?:no|oh|wait|sorry|actually|i mean|i meant|rather|or rather|correction|well|hold on|hang on|"
                    r"make (?:it|that)|let's say)\b(?! (?:about|for the|that|to (?:hear|say|bother))\b)(?=[\s,;.–—-])[\s,;.–—-]*)+"
                    r"|\s(?:(?:no|oh|or|wait|sorry|i) (?:no|wait|sorry|mean|meant|rather)|sorry(?! (?:about|for the|that|to (?:hear|say|bother))\b)|actually(?= \d))\b[\s,;.–—-]*)")
NEGATED = re.compile(r"(?i)\b(?:not(?! it\b)|never|without|nobody|nothing|none|cannot|dunno)\b|n[’']t\b|\bno (?!(?:wait|no|sorry|actually|oh|i|we|you|he|she|it|they|that|this|the|problem|worries)\b)(?=\w)")
HALF = re.compile(r"(?i)\bhalf\b(?! past)")


def segments(text):
    """The parts of a sentence between the words that correct it. An "actually" at its start corrects nothing in it."""
    parts = [part for part in MARKER.split(text) if part and re.search(r"\w", part)]
    first = [] if MARKER.match(text) else parts[:1]
    rest = []
    for before, part in zip([""] + parts, parts):
        denied = re.match(r"(?i)[\s,]*not ([^,.;]+), (?P<goes_on>but |and |so |because )?", part)
        if denied:  # "sorry, not peanuts, cashews" and "not red, but blue", but "no wait, not too wide, but the colour is wrong"
            denies, said = telling_words(denied.group(1)) - MAY_BE_DROPPED, telling_words(before)
            similar = denies & said and not NEGATED.search(before) and not set(compared_words(denied.group(1))) & PLACE_WORDS
            if not denied.group("goes_on") or denies <= said or similar:
                part = part[denied.end(1) + 2:]
        rest.append(part)
    return first + rest[len(first):]


JOINED = re.compile(r"(?<=\d) (?=\d)")  # "one thirty over ninety" and "130/90"
# Small words that must be in the answer.
MUST_STAY = {stem(word) for word in "right left half only never not without maybe am pm".split()}


def main_words(words):
    """The words that a correction or its answer can't lose."""
    words = ["not" if word in ("t", "cannot") else word for word in words]  # "don't"
    return [word for word in words if word in MUST_STAY or weight(word) > 1 and word not in MAY_BE_DROPPED]


PRONOUNS = {stem(word) for word in "i we you he she it they".split()}


def drops_an_item(gone, new):
    """Would the new words take the place of more than the last item of a list? "Some butter and two onions, no, three onions"
    leaves the butter there. "Only onions" may replace the whole list."""
    if "and" not in gone:
        return False
    # "Carla and I" is a list, "oranges, and it has to rest" and "oranges, and the batter has to rest" are not
    more = any(word == "and" and not cleanup_rules.has_verb(new[i + 1:i + 5])
               and (after not in PRONOUNS or not then or then in PLACE_WORDS | WEEKDAYS)
               for i, (word, after, then) in enumerate(zip(new, new[1:], new[2:] + [""])))
    if more or {"only", "just"} & set(new) and not has_number(new):
        return False
    at = gone.index("and")
    before, last = main_words(gone[:at]), set(main_words(gone[len(gone) - gone[::-1].index("and"):]))
    if not last:
        return False
    if not before or last & set(new) and not set(before) & set(new):
        return True  # it starts in the middle of the list, or the last item is what is said again
    return "with" not in gone[:at]  # "the large pizza with ham and pineapple, no, the small margherita"


def denies_only(old, new):
    """Does every "not" of the old words stand before a word that is said again? "Emma will not come, no wait, Emma will come late"."""
    denied = [after for word, after in zip(old, old[1:]) if word == "no"]  # "no onions"
    old = main_words(old)
    denied += [after for word, after in zip(old, old[1:] + [""]) if word in ("not", "never", "without", "only")]
    return set(denied) <= set(new)


def may_go(old, start, end, new, one, names=frozenset()):
    """May a correction replace old[start:end] with the new words? It does so at the last place that fits."""
    gone, rest = old[start:end], old[end:]
    main, instead = main_words(gone), main_words(new)
    if not main or not instead and not one:
        return False
    if start == 0 and not main_words(rest) and new[:2] == old[:2] and denies_only(old, new):
        return True
    if drops_an_item(gone, new):
        return False
    if instead and old[max(0, start - 1):start] == ["and"] and instead[0] in gone and set(gone[:gone.index(instead[0])]) & PLACE_WORDS:
        return False  # "Oma and Uncle Fred on Easter Sunday, sorry, Easter Monday": Uncle Fred stays
    for alike in (lambda word: word in WEEKDAYS, lambda word: word[0].isdigit()):  # "Sarah and Tom on Thursday, sorry, Friday": Tom stays
        first = next((word for word in instead if word not in MUST_STAY), "")  # "no, only on Saturday"
        if first and alike(first) and any(map(alike, main)) and not alike(main[0]):
            return False
    if times(old[max(0, start - 1):end]) and not has_number(new) and not set(new) & (TIME_WORDS | WEEKDAYS) and new[0] not in ("i", "we"):
        return False  # "at the library on Friday, no, at the town hall": it is still on Friday
    if set(main) & {"not", "never", "without", "only"} - set(instead) or "half" in main and len(main) > 2 and "half" not in instead:
        return False  # "Don't park in the front yard, I mean the back yard"
    if one:
        return len(main) == 1 and bool(main_words(rest[:1]))
    places = same_places(old, new)
    if places and main_words(old[:start]) != main_words(old[:places[-1]]) and not set(main) & set(instead):
        return False  # "in the cupboard under the stairs, sorry, in the attic"
    count = len(instead) + ("and" in gone and new[-2:] in (["and", "i"], ["and", "me"]))  # "Anna and Ben, no wait, Carla and I"
    if len(set(main) - set(instead)) > max(1, count) and not (places or set(main) <= set(replaced_end(old, new))):
        return False
    if not main_words(rest):
        return True
    same = set(main) & set(instead)
    if same:  # "two litres of milk, actually three litres"
        return not same & set(rest)
    if names and set(instead) <= names:
        return set(main) <= names and not set(rest) & names
    if set(new) & WEEKDAYS:
        return bool(set(gone) & WEEKDAYS) and not set(rest) & WEEKDAYS
    if has_number(new):
        if len(new) > 1 and not places and not times(new) and not times(old[max(0, start - 1):end]):
            rest = [word for word in rest if word not in times(rest)]  # "for four at seven, make that six people"
        return has_number(gone) and not has_number(rest)
    if new[0] in ARTICLES and set(old[max(0, start - 1):start + 1]) & ARTICLES and next(iter(rest)) in PLACE_WORDS:
        return not set(rest) & ARTICLES  # "I took the old bike to work, no, the car"
    return bool(places)


def stands_corrected(text, answer):
    """Is a corrected sentence in the answer as the old one with the new words in the place of some of its words?
    None if that can't be told, as when the correction is a sentence of its own."""
    parts = segments(text)
    if not 1 < len(parts) < 6 or len(text.split()) > 80:
        return None
    names = frozenset(names_in(text))
    options, words, answer = [compared_words(parts[0])], answer, " " + " ".join(main_words(answer)) + " "
    for number, part in enumerate(parts[1:], 2):
        pieces = part.split(",")
        if is_a_sentence(pieces[0]) or is_a_sentence(part) and len(pieces) < 2:
            return None
        new = compared_words(part)
        cuts = {len(compared_words(",".join(pieces[:i]))) for i in range(1, len(pieces) + 1)} | {len(new)}
        ones = {cut - 1 for cut in cuts if cut > 1 and new[cut - 1] in ("1", "ones") and re.search(r"(?i)\bones?\b", part)}
        found = {}
        for old in options:
            for start in range(max(0, len(old) - 40), len(old)):
                for end in range(start + 1, len(old) + 1):
                    for cut, one in [(cut, False) for cut in cuts] + [(cut, True) for cut in ones]:
                        if not may_go(old, start, end, new[:cut], one, names):
                            continue
                        # "only in Firefox, no, only in Safari", "pay half the rent on Monday, no, half on Friday"
                        said = set(old[:start]) & ({"only", "not", "never"} | ({"half"} if new[1:2] and new[1] in PLACE_WORDS else set()))
                        now = old[:start] + [word for word in new[:cut] if word not in said] + old[end:] + new[cut + one:]
                        key = " ".join(main_words(now))
                        if number == len(parts) and (f" {key} " in answer or f" {JOINED.sub('', key)} " in JOINED.sub("", answer)) and not (
                                not main_words(old[:start]) and f" {main_words(old[start:end])[-1]} {key} " in answer  # "to Marta and Helen"
                                or not main_words(old[end:]) and any(f" {key} {word} " in answer for word in main_words(old[start:end])[-1:] if word not in new)
                                or new[0] in PLACE_WORDS and not same_places(old, new) and set(old[max(0, start - 3):end]) & PLACE_WORDS
                                and not any(words[i:i + 2] == new[:2] for i in range(len(words)))):  # "under the flowerpot"
                            return True
                        if len(found) < 200:
                            found[key] = now
        options = list(found.values())
    return False


def is_corrected(text, in_order, new=0):
    """Does the answer hold the corrected sentence: all of the last part, and of the parts before no less than the correction replaces?"""
    stands = stands_corrected(text, in_order)
    if stands is not None:
        return stands
    answer, parts = set(in_order), [compared_words(part) for part in segments(text)]
    if len(parts) < 2:
        return False
    if len(set(parts[-2][:4]) & set(parts[-1][:4])) > 1 or parts[-1][:1] and parts[-1][0] in cleanup_rules.IMPERATIVES:
        wrong, right = main_words(parts[-2]), main_words(parts[-1])  # "call Anna at six, no wait, call Ben at six": not both
        pair = [word for word in wrong if word not in right][-1:] + [word for word in right if word not in wrong][:1]
        if len(pair) == 2 and f" {' '.join(pair)} " in f" {' '.join(main_words(in_order))} ":
            return False
    denied, now, given = ({after for word, after in zip(words, words[1:]) if word == "not"} for words in map(main_words, (parts[-2], parts[-1], in_order)))
    if (denied - now) & set(parts[-1]) & given:
        return False  # "She can't come on Friday, no wait, she can come on Saturday"
    if ONE.search(text) and parts[-1][-1:] == ["1"]:
        parts[-1].pop()  # "the small suitcase, no, the big one"
    for part, later in zip(parts, parts[1:]):
        telling, instead = ({word for word in words if weight(word) > 1} - MAY_BE_DROPPED for words in (part, later))
        lost, replaced = telling - answer - instead, replaced_end(part, later)
        if times(part) - answer and not has_number(later) and not set(later) & (TIME_WORDS | WEEKDAYS) and not is_a_sentence(" ".join(later)):
            return False  # "at the library on Friday, no, at the town hall": it is still on Friday
        if len(lost) > max(1, len(instead - telling)) + new and not lost <= set(replaced):
            return False
        # "under the mat, no wait, in the flowerpot"
        if lost and replaced and replaced[0] in PLACE_WORDS and replaced[0] != later[0] and not any(
                in_order[i:i + 2] == later[:2] for i in range(len(in_order))):
            return False
    # "make that two at night": the "two" of "two in the morning" does not do.
    last = parts[-1][:2]
    if len(last) > 1 and last[0][0].isdigit() and any(last[0] in part for part in parts[:-1]) and (weight(last[1]) > 1 or last[1] in PLACE_WORDS | {"am", "pm"}) and not any(
            in_order[i:i + 2] == last for i in range(len(in_order))) and not new:
        return False
    if "".join(word for word in parts[-1] if word[0].isdigit()) in answer:  # "one thirty over ninety" and "130/90"
        answer |= {word for word in parts[-1] if word[0].isdigit()}
    halves = {"half"} if answer & {"0.5", "½"} else set()
    if set(main_words(parts[-1])) & MUST_STAY - {"am", "pm", "not"} - answer - halves:
        return False
    return len({word for word in parts[-1] if weight(word) > 1} - MAY_BE_DROPPED - answer) <= new


ONE = re.compile(r"(?i)\b(?:the|an?|my|that|this) (?:[\w'-]+ ){1,3}ones?[\s.,!?…]*$")
ARTICLES = {"the", "a", "an", "my", "your", "our", "his", "her", "their"}


TIME_WORDS = {stem(word) for word in "week weekend month year day morning afternoon evening night noon midnight now later soon earlier".split()}


def times(words):
    """The days, and the numbers in "at 6" and "by 5"."""
    return {word for before, word in zip([""] + words, words)
            if word in WEEKDAYS or word[0].isdigit() and before in ("at", "by", "on", "until", "before", "after")}


def replaced_end(part, later):
    """What "at the office" replaces in "at the main station": all from the last such word on."""
    group = next((group for group in (PLACE_WORDS, ARTICLES) if later and later[0] in group), ())
    places = [i for i, word in enumerate(part) if word in group]
    same = [i for i, word in enumerate(part) if later and word == later[0] and word in PLACE_WORDS]
    if same and not any(word in WEEKDAYS or word[0].isdigit() for word in part[same[-1]:]):
        return part[same[-1]:]  # "at the library on King Street, no, at the town hall"
    return part[places[-1]:] if places else []


def that_counts(text):
    """The part of a sentence that holds after its corrections. A "not" stays when only a detail is corrected."""
    parts = segments(text)
    if len(parts) < 2 or is_a_sentence(parts[-1]) or (
            parts[-1].lower().split()[:2] == parts[0].lower().split()[:2] and denies_only(*map(compared_words, (parts[0], parts[-1])))):
        return parts[-1] if parts else ""
    return max(reversed(parts), key=lambda part: len(NEGATED.findall(part)))


def lost_a_small_word(said, final):
    """Is a "not", "half" or "only" missing that turns the meaning around?"""
    said = " ".join(map(that_counts, said))
    return (len(NEGATED.findall(final)) < len(NEGATED.findall(said))
            or bool(HALF.search(said)) and not re.search(r"(?i)\bhalf\b|[.,]5|:30|½|50", final)
            or bool(re.search(r"(?i)\bonly\b", said)) and not re.search(r"(?i)\b(?:only|just|except|unless)\b", final))


def answer_parts(words):
    """The numbers inside the numbers: "130/80" counts as 13080 and holds 130 and 80."""
    return {word[start:end] for word in words if word.isdigit() and len(word) < 13
            for start in range(len(word)) for end in range(start + 1, len(word) + 1)}


def align(units, final):
    """Find out which units are in the answer: the choice that explains most of its words."""
    answer = compared_words(final)
    places_of = {}
    for j, word in enumerate(answer):
        places_of.setdefault(word, []).append(j)
    best, steps = [0] * (len(answer) + 1), []  # best[j]: the most that explains the first j words
    for unit in units:
        # A unit counts as kept when more than a quarter of it is there. Weights are times 4 for this.
        rows = [[value - sum(map(weight, unit.words)) for value in best]]
        for word in unit.words:
            above, row = rows[-1], list(rows[-1])
            for j in places_of.get(word, ()):  # rows never fall, so a better value only spreads to the right
                value, k = above[j] + 4 * weight(word), j + 1
                while k < len(row) and row[k] < value:
                    row[k] = value
                    k += 1
            rows.append(row)
        steps.append((best, rows))
        best = [max(pair) for pair in zip(best, rows[-1])]
    j, found = len(answer), {}
    for unit, (before, rows) in zip(reversed(units), reversed(steps)):
        if rows[-1][j] <= before[j]:
            continue
        i, places = len(unit.words), {}
        while i:
            if rows[i][j] == rows[i - 1][j]:
                i -= 1
            elif rows[i][j] == rows[i][j - 1]:
                j -= 1
            else:
                i, j = i - 1, j - 1
                places[i] = j
        found[unit] = places
    # "Fifty euros for the table, scratch that, make it sixty.": the new value stands inside the first part.
    free = collections.Counter(answer) - collections.Counter(answer[j] for places in found.values() for j in places.values())
    for unit in units:
        if unit not in found and unit.telling and not collections.Counter(unit.telling) - free:
            free -= collections.Counter(unit.telling)
            unit.kept = True
    said = {word for unit in units for word in unit.words}
    for unit in units:  # "I talked to Mike and Steve.": the words that both sentences have are there once
        others = {word for other in units if other is not unit for word in other.telling}
        unit.kept |= bool(set(unit.telling) - others) and set(unit.telling) <= set(answer)
    kept = [unit for unit in units if found.get(unit)]
    for number, unit in enumerate(kept):
        places = found[unit]
        start = max(found[kept[number - 1]].values()) + 1 if number else 0
        end = min(found[kept[number + 1]].values()) if number + 1 < len(kept) else len(answer)
        # Words that nobody said stand for some of its own, as in "5 km".
        new = sum(weight(word) > 1 and word not in said for word in answer[start:end])
        lost = sum(weight(word) > 1 and i not in places for i, word in enumerate(unit.words))
        unit.kept = True
        unit.mostly = 2 * sum(weight(unit.words[i]) for i in places) > sum(map(weight, unit.words))
        unit.intact = unit.mostly and lost <= new
        spots = sorted(places.values())
        unit.verbatim = len(spots) == len(unit.words) and spots[-1] - spots[0] == len(spots) - 1
        unit.new = new
    for unit in units:
        lost = {word for word in set(unit.telling) - set(answer) if word not in MAY_BE_DROPPED}
        other_number = any(word[0].isdigit() and word not in said for word in answer)
        few = len(lost) <= unit.new and (
            unit.new and not other_number or not any(word[0].isdigit() and word != "1" for word in lost))
        unit.complete = unit.kept and (few or is_corrected(unit.text, answer, unit.new))


def how_many(command):
    """The numbers of sentences that a command can take back."""
    several = re.search(rf"(?i)\b(?:({'|'.join(SEVERAL)})|(\d+)) (?:of )?(?:sentence|line|thing|one|point|item)", command)
    if not several:
        return (1,)
    number = int(several.group(2) or SEVERAL[several.group(1).lower()])
    return (2, 3, 4) if several.group().lower().startswith("few") else (number,)


# "Delete the last sentence. And the one before that."
ONE_MORE = re.compile(rf"(?i)[\s,]*(?:(?:and|also|plus|no|then|{TAKE_BACK}|{MAY_ASK}),? )*the (?:one|sentence|line|thing) before "
                      r"(?:that|it|this)(?: one)?(?:,? (?:too|as well|also))?(?=[\s.,!?…]*$)")


def split_at_commands(ruled):
    """The dictation as Units, and for each command (match, match with what follows "never mind", Unit, is it a request)."""
    parts, start = [], 0
    for sentence in sentences(ruled):
        start, at = ruled.index(sentence, start), 0
        for cut in ANY_CUT.finditer(sentence):
            if cut.start() < at:
                continue
            parts.append(Unit(sentence[at:cut.start()], whole=False))
            named = NEVER_MIND_THE.match(sentence, cut.start())
            if named and not named.group("the") and not any(
                    isinstance(part, Unit) and set(part.telling) & telling_words(named.group(1)) for part in parts):
                named = None  # "Never mind, Tom knows", but "Never mind Rita"
            at = named.end() if named else cut.end()
            at += OF_THE_COMMAND.match(sentence[at:]).end()
            asked = LAST_PART.search(cut.group()) and cleanup_rules.is_said_to_the_reader(ruled, start + cut.start())
            parts.append((cut, named, Unit(sentence[cut.start():at]), asked))
        parts = [part for part in parts if not isinstance(part, Unit) or part.words]
        one_more = ONE_MORE.match(sentence[at:]) if parts and isinstance(parts[-1], tuple) else None
        rest = Unit(sentence[at:], whole=not at)
        parts.append((one_more, None, rest, False) if one_more else rest)
        start += len(sentence)
    parts = [part for part in parts if not isinstance(part, Unit) or part.words]
    # "Never mind. Scratch that." is one command.
    return [part for part, following in zip(parts, parts[1:] + [None])
            if isinstance(part, Unit) or part[0].group().lower() not in ("never mind", "nevermind") or not isinstance(following, tuple)]


def reached(stack, count, after):
    """The groups of units that a command after `stack` can take back when it takes `count` sentences."""
    groups, group = [], []
    for place in range(len(stack) - 1, -1, -1):
        unit = stack[place]
        group = group + [unit]
        kind = kind_of_remark(unit.text, stack[place - 1].text if place else "", unit.whole, after)
        if kind == "yes" and place:
            continue
        if kind == "maybe" and count == 1:
            groups.append(group)
            continue
        count -= 1
        if not count:
            break
    return groups + [group] if group else [[]]


def lost_the_last_words(unit, number, answer):
    """Is all of a sentence there but its last words, as after "remove the last two words"?"""
    spots = [match.start() for match in re.finditer(r"[\w'’$€£.,:-]*\w", unit.text)]
    if len(spots) <= number:
        return not unit.kept
    head, tail = compared_words(unit.text[:spots[-number]]), compared_words(unit.text[spots[-number]:])
    telling = {word for word in tail if weight(word) > 1} - set(head)
    return all(word in answer for word in head if weight(word) > 1) and not telling & answer and not unit.verbatim


def lost_the_last_items(unit, number, answer):
    """The same for the items of a list in a sentence, or None if there is no list."""
    items = [telling_words(item) for item in re.split(r"(?i),|\band\b|\bor\b", unit.text)]
    items = [item for item in items if item]
    if "," not in unit.text or len(items) <= number:
        return None
    return set().union(*items[:-number]) <= answer and not any(item <= answer for item in items[-number:])


def as_said(final, ruled):
    """The answer with names split where the dictation splits them: "Rabbit MQ" for "RabbitMQ"."""
    words = re.findall(r"[^\W\d_]+", ruled)
    known = {word.lower() for word in words}
    split = {(one + two).lower(): f"{one} {two}" for one, two in zip(words, words[1:]) if len(one) > 1 and len(two) > 1}
    return re.sub(r"[^\W\d_]+", lambda word: word.group() if word.group().lower() in known else split.get(word.group().lower(), word.group()), final)


def can_be_the_answer(final, ruled):
    """Do the commands in the dictation explain everything that is not in the answer, and did they take something along?

    A command either stays as said, because it asks the reader, or it goes together with the words it takes back."""
    parts = split_at_commands(ruled)
    final = as_said(re.sub(r"(?m)^\s*(?:\d+[.)]|[-*•])\s+", "", final), ruled)
    answer = compared_words(final)
    said = sum(len((part if isinstance(part, Unit) else part[2]).words) for part in parts)
    if said * len(answer) > MOST_COMPARED or len(parts) > MOST_PARTS:
        return False
    whole_answer, in_order, answer = final, answer, set(answer)
    align([part if isinstance(part, Unit) else part[2] for part in parts], final)
    for place, part in enumerate(parts):  # what people say about their own words beside a command may go
        if isinstance(part, Unit) and any(isinstance(other, tuple) for other in parts[max(0, place - 1):place + 2]):
            after = place and isinstance(parts[place - 1], tuple)
            if after and not part.whole:
                earlier = [unit.text for unit in parts[:place] if isinstance(unit, Unit) and unit.telling]
                told = place + 1 < len(parts) and isinstance(parts[place + 1], Unit) and set(part.telling) <= set(parts[place + 1].telling)
                part.reason = bool(earlier) and (is_about_the_words(part.text, earlier[-1])
                                                 or bool(part.telling) and told)  # "it was bed eight. Bed eight had a fall."
                part.optional |= part.reason
            part.optional |= (cleanup_rules.is_aside(part.text) or part.words == [stem("please")]
                              or not after and not part.telling and bool(ABOUT_SPEAKING.search(part.text)))
    tried = [0]

    def is_still_there(unit, whole, others):
        if not unit.telling:
            return unit.verbatim and (unit.whole or len(unit.words) > 1) and not cleanup_rules.ONLY_LEAD_WORDS.fullmatch(unit.text.strip(" .,!?…"))
        own = set(unit.telling) - others  # the words that no other sentence has
        own = own - {"only"} or own  # without its "only" it is still there
        return (unit.mostly if whole else unit.intact) or bool(own) and own <= answer

    def explains(place, stack, gone=()):
        tried[0] += 1
        if tried[0] > MOST_TRIED:
            return False
        if place == len(parts):
            others = {word for unit in stack for word in unit.telling}
            if any(whole == "all" and len((answer & set(unit.telling)) - others - MAY_BE_DROPPED) > 1
                   and not only_its_last_clause_went(unit.text, answer) for unit, whole in gone):
                return False  # half of the sentence is still there
            return (all(unit.complete or unit.optional for unit in stack)
                    and not lost_a_small_word([unit.text for unit in stack if not unit.optional], whole_answer)
                    and not any(is_still_there(unit, whole, others) for unit, whole in gone))
        part = parts[place]
        if isinstance(part, Unit):
            return explains(place + 1, stack + [part], gone)
        cut, named, command, asked = part
        following = []  # what may stand in place of the words that go
        for unit in parts[place + 1:place + 3]:
            if isinstance(unit, tuple):
                break
            following.append(unit)
            if not unit.reason:
                break
        rest = following[0].text if following else ""
        after = following[-1].text if following else ""
        if command.intact or command.kept and LAST_PART.search(cut.group()):  # it may be there in other words
            return explains(place + 1, stack, gone)
        odd = False
        goes_on = re.match(r" ([a-z][\w']*)", cut.string[cut.end():])  # "scratch that itch", "delete that row from the table"
        if goes_on and not LAST_PART.search(cut.group()) and not named and "mind" not in cut.group().lower() and not (
                cleanup_rules.opens_clause(goes_on.group(1)) and goes_on.group(1) not in ("and", "then", "so") or goes_on.group(1) in VALUES or goes_on.group(1) in ("please", "i")):
            if not (re.match(r"(?i)(?:scratch|strike)", cut.group()) and stack and following):
                return False
            odd = True  # "Send it to Dana scratch that to Omar": only if it is the same sentence with other words
        if NEVER_MIND_WHAT.match(cut.string, cut.start()):
            return False
        if asked or place and isinstance(parts[place - 1], Unit) and not parts[place - 1].whole and REPORTS_IT.search(parts[place - 1].text):
            return False
        if re.match(r"(?i)(?:ignore|disregard) that", cut.group()) and not (stack and cleanup_rules.says_again(stack[-1].text, after)):
            return False  # "You may get an email from billing. Ignore that."
        ways = []
        if named:
            thing = telling_words(named.group(1))
            about = next((unit for unit in reversed(stack) if set(unit.telling) & thing), None)
            if about:  # the last sentence about it goes, or its part about it
                joined = re.search(r"(?i),|\b(?:and|or|because|since|while|when|if|so)\b", about.text.strip(" .,!?…"))
                rest = set(about.telling) - thing
                own = thing & set(about.telling) - {word for unit in parts if isinstance(unit, Unit) and unit is not about for word in unit.telling}
                if re.match(r"(?i)[\s,]*(?:it|that|this|he|she|they)\b", after):  # "Never mind the hotfix, it is already merged."
                    own = set()
                if about.intact or own and own <= answer or (joined or about.kept) and len(rest - answer) > about.new:
                    return False
                return explains(place + 1, [unit for unit in stack if unit is not about], gone)
            if not POINTS_BACK.search(named.group(1)):
                return False  # nothing was said about it: "Never mind the dog, he is friendly."
            ways = reached(stack, 1, after)
        else:
            for count in how_many(cut.group()):
                ways += reached(stack, count, after)
        if place and isinstance(parts[place - 1], tuple) and cut.re is ANY_CUT and not (
                LAST_PART.search(cut.group()) and LAST_PART.search(parts[place - 1][0].group())):  # "Scratch that. Scratch that." can be one command
            ways.append([])
        words = re.search(r"(?i)\b(\w+) words?$", cut.group())
        if words:  # "remove the last two words": the rest of the sentence stays
            number = SEVERAL.get(words.group(1).lower(), int(words.group(1)) if words.group(1).isdigit() else 1)
            return bool(stack) and lost_the_last_words(stack[-1], number, answer) and explains(place + 1, stack[:-1], gone)
        replaces = stack and following and not LAST_PART.search(cut.group())
        if replaces and telling_words(cleanup_rules.said_before_it(stack[-1].text, following[-1].text)) - MAY_BE_DROPPED - answer - {
                word for word in answer_parts(in_order)}:
            return False  # "The rent is due Monday and the deposit is due Friday, scratch that, the deposit is due Thursday."
        if replaces:
            others = collections.Counter(word for unit in parts if isinstance(unit, Unit) and unit is not stack[-1] for word in unit.words)
            taken_out = re.fullmatch(r"(?i)[\s,]*(?:and |but |just )?(?:not|no|without) (.+?)[\s.,!?…]*", following[-1].text)
            taken_out = telling_words(taken_out.group(1)) & set(stack[-1].telling) if taken_out else set()
            if taken_out:  # "We invited Anna and Ben. Scratch that, not Ben."
                if any(in_order.count(word) >= others[word] for word in taken_out) and not following[-1].kept:
                    return False
                if not taken_out & answer and set(stack[-1].telling) - taken_out <= answer:
                    following[-1].complete = following[-1].optional = True
                    return explains(place + 1, stack[:-1], gone)
            if replaced_too_early(stack[-1], following[-1], in_order, others):
                return False
            went = is_repaired(stack[-1], following[-1], in_order)
            if went is not None and (not went or any(in_order.count(word) <= others[word] for word in went)):
                following[-1].complete = True
                if explains(place + 1, stack[:-1], gone):
                    return True
            if odd:
                return False
            # "It won't be fixed today, scratch that, tomorrow.": the new word may not go to another sentence.
            behind = cut.string[cut.end():]
            directly_after = behind.lstrip().startswith(",") and behind.strip(" ,").startswith(following[-1].text.strip(" ,"))
            main = {word for word in stack[-1].telling[:-1] if not word[0].isdigit()} - set(following[-1].telling) - set(others) - MAY_BE_DROPPED
            if (main and len(following) == 1 and not main & answer and directly_after and set(following[-1].telling) & answer
                    and len(following[-1].words) < 4 and not following[-1].optional and not re.match(r"(?i)[\s,]*(?:it|he|she|they|we|i|you|that)\b", following[-1].text)
                    and not set(following[-1].telling) & set(stack[-1].telling)
                    and not re.search(r"(?i)\b(?:is|are|was|were|will|can)\b", following[-1].text)):
                return False
            # "The fridge is broken and the milk went bad, scratch that, the freezer.": when a part of the sentence stays,
            # no more of it may be missing than the new words can stand for.
            own = set(stack[-1].telling) - set(following[-1].telling) - set(others)
            unsaid = {word for word in answer if weight(word) > 1 and word not in others and word not in stack[-1].words}
            negated = sum(word in NEGATIONS for word in stack[-1].words)
            if (own & answer and negated and not cleanup_rules.full_clause(following[-1].text)
                    and sum(word in NEGATIONS for word in in_order) < negated + sum(others[word] for word in NEGATIONS)):
                return False  # "I can't come on Friday, scratch that, Saturday."
            missing = {word for word in own - answer if not any(word in other for other in unsaid)}  # "Docker file", "Dockerfile"
            if (own & answer and not following[-1].whole and not following[-1].optional and not cleanup_rules.full_clause(following[-1].text)
                    and len(missing) > max(1, len(set(following[-1].telling) - set(stack[-1].telling))) + len(unsaid)):
                return False
        if stack and following and not following[-1].whole and not LAST_PART.search(
                cut.group()) and not cleanup_rules.full_clause(following[-1].text):
            # "Forty of the white and twelve of the primer. Cut that, fourteen of the primer.": the white stays.
            same = [n for n, word in enumerate(stack[-1].telling) if word in following[-1].telling]
            says_it = re.match(r"(?i)[\s,]*(?:it|he|she|they|we|i|you) [a-z]", following[-1].text)  # "it fails locally too"
            if same and same[0] > 1 and not says_it and not set(stack[-1].telling[:same[0]]) & answer:
                return False
        numbers = [word for word in stack[-1].words if word[0].isdigit()] if stack else []
        changed = sum(word[0].isdigit() for word in compared_words(rest))
        if (not LAST_PART.search(cut.group()) and len(numbers) > changed > 0
                and (set(stack[-1].telling) - telling_words(rest)) & answer and not set(numbers[:-changed]) <= answer
                and "".join(numbers[:-changed]) not in "".join(word for word in in_order if word[0].isdigit())):  # "one thirty over eighty"
            return False  # "Five hundred to savings and two hundred to checking, scratch that, three hundred."
        if re.search(r"(?i)\bitems?$", cut.group()) and stack:
            fits = lost_the_last_items(stack[-1], how_many(cut.group())[0], answer)
            if fits is not None:
                return fits and explains(place + 1, stack[:-1], gone)
        if re.search(r"(?i)\b(?:item|thing|one|point|part|bit)s?$", cut.group()):
            # "We need milk, eggs and bread. Remove the last item.": what stands before the bread stays.
            ways = [group for group in ways if not any(
                "," in unit.text and unit.kept and any(
                    a not in answer and b in answer for a, b in zip(unit.telling, unit.telling[1:])) for unit in group)]
        whole = bool(re.search(r"(?i)\b(?:sentence|line)s?$", cut.group()))  # nothing of it may stay
        if not LAST_PART.search(cut.group()) and following and following[-1].whole and is_a_sentence(following[-1].text) and not (
                stack and cleanup_rules.says_again(stack[-1].text, after)):
            whole = "all"
        return any(explains(place + 1, stack[:len(stack) - len(group)], gone + tuple((unit, whole) for unit in group)) for group in ways)

    return explains(0, [])


LAST_PART = re.compile(rf"(?i)\b{cleanup_rules.LAST_PART}\b")
MOST_COMPARED = 400000  # words of the dictation times words of the answer, about 0.1 s
MOST_PARTS = 400
MOST_TRIED = 5000


def lost_something(final, ruled):
    """Is something missing from the answer that nothing in the dictation takes back or says again?"""
    units = [Unit(sentence) for sentence in sentences(ruled)]
    if len(units) > MOST_PARTS or sum(len(unit.words) for unit in units) * len(final.split()) > MOST_COMPARED:
        return False
    final = as_said(final, ruled)
    align(units, final)
    in_order = compared_words(final)
    answer, small = set(in_order), []
    said = {word for unit in units for word in unit.words}
    new = {word for word in answer - said if weight(word) > 1} - {stem(word) for word in ("morning", "afternoon", "evening", "night")}  # am, pm
    for number, unit in enumerate(units):
        if cleanup_rules.is_aside(unit.text) or cleanup_rules.may_be_aside(unit.text) and len(set(unit.telling) - ABOUT_WORDS) < 2:
            continue
        following = units[number + 1].text if number + 1 < len(units) else ""
        if cleanup_rules.says_again(unit.text, following):
            continue  # it may be replaced
        if (CORRECTS.match(following.lstrip()) or MARKER.match(following)) and segments(following):  # "Give her three at night. Actually, make that two at night."
            correction = segments(following)[-1]
            if is_a_sentence(correction):
                if len(telling_words(correction) - MAY_BE_DROPPED - answer) > len(new) or set(main_words(compared_words(correction))) & MUST_STAY - answer:
                    return True
                wrong, right = main_words(unit.words), main_words(compared_words(correction))
                pair = [word for word in wrong if word not in right][-1:] + [word for word in right if word not in wrong][-1:]
                if len(pair) == 2 and f" {' '.join(pair)} " in f" {' '.join(main_words(in_order))} ":
                    return True  # "Send it to Marta. Actually, send it to Helen.": not to both
            elif telling_words(correction) and not is_corrected(unit.text.rstrip(" .!?") + ", no wait, " + correction, in_order, len(new)):
                return True
            else:
                small.append(unit.text)
            continue
        small.append(unit.text)
        telling = set(unit.telling)
        numbers = {word for word in telling if word[0].isdigit() and word != "1"}
        if len(telling - numbers) > 1 and not unit.kept and len(telling & answer) * 2 < len(telling):
            return True
        if len(segments(unit.text)) > 1 and not is_corrected(unit.text, in_order, len(new)):
            return True
        if len(segments(unit.text)) < 2 and numbers - answer and not any(word[0].isdigit() for word in new):
            return True
    return lost_a_small_word(small, final)


def check_answer(answer, text, ruled, flags):
    """The inside of the one <final> block, or ModelError if it cannot be a cleanup of the text."""
    answer = answer.strip()
    if not (answer.startswith("<final>") and answer.endswith("</final>") and len(answer) >= 15):
        raise ModelError("unusable", "no single <final> block")
    final = answer[7:-8].strip()
    # The dictation may name the tags, but a block that ends and starts again is two blocks.
    end = final.find("</final>")
    if end >= 0 and "<final>" in final[end:]:
        raise ModelError("unusable", "more than one <final> block")
    if len(final) > 3 * len(text) + 200:
        raise ModelError("unusable", "much longer than the dictation")
    if not final:
        if "ambiguous-cut" in flags and takes_everything_back(ruled):
            return ""
        raise ModelError("unusable", "empty")
    if len(NEGATED.findall(final)) > max(len(NEGATED.findall(said)) for said in (text, ruled)):
        raise ModelError("unusable", "a word such as not was added")
    if "ambiguous-cut" not in flags:  # only a cut may remove most of it
        words = len(ruled.split())
        if words >= 12 and len(final.split()) * 3 < words:
            raise ModelError("unusable", "most of the dictation is missing")
        if lost_something(final, ruled):
            raise ModelError("unusable", "something is missing that was not taken back")
    if ("ambiguous-cut" in flags or cleanup_rules.CUT_THE_LAST.search(ruled)) and not can_be_the_answer(final, ruled):
        raise ModelError("unusable", "the commands do not explain what is missing, or what they take back is still there")
    if not re.search("[‘’“”]", text):  # models like curly quotes, code and commands do not
        final = re.sub("[‘’]", "'", re.sub("[“”]", '"', final))
    return final


def ask_models(text, deadline, accept):
    """(model, answer) from the first model with a good answer, or ModelError.

    Claude alone while it is healthy, and Codex if Claude fails early enough.
    Otherwise every model that may work again is asked at the same time, so
    finding out whether Claude is back never costs the person any time.
    """
    askable = [m for m in MODELS if m.may_be_asked(text)]
    if not askable:
        raise ModelError(CLAUDE.down or "timeout", "not asked, it failed less than a minute ago")
    backup = None
    if askable == [CLAUDE]:
        backup = CLAUDE
    elif CLAUDE in askable and CLAUDE.healthy(text):
        askable, backup = [CLAUDE], CODEX
    results = queue.Queue()

    def ask(model):
        try:
            results.put((model, model.clean(text, deadline, accept), None))
        except Exception as e:
            results.put((model, None, e))

    for model in askable:
        in_background(ask, model)
    running, error = len(askable), None
    while running:
        try:  # each model keeps to the deadline itself, but starting one can take longer
            model, answer, failure = results.get(timeout=max(deadline - now(), 0) + 0.1)
        except queue.Empty:
            raise error or ModelError("timeout", "no answer in time") from None
        running -= 1
        if not failure:
            return model, answer
        known = isinstance(failure, ModelError)
        log(f"{model.name} failed:", failure if known else describe(failure))
        if model is CLAUDE or not error:
            error = failure if known else ModelError("unusable")
        # A refusal would only be repeated by the same model.
        if backup and deadline - now() > BACKUP_NEEDS_S and (
                backup is not model or error.kind in ("exited", "unusable")):
            in_background(ask, backup)
            backup, running = None, running + 1
    raise error


def clean(text, started):
    """(source, cleaned text) for one dictation. Always gives something to paste."""
    try:
        ruled, flags = cleanup_rules.clean(text)
    except Exception as e:  # a rules bug must never block dictation
        ruled, flags = text, ["rules-error " + describe(e)]
    if not flags:
        log(f"rules only in {(now() - started) * 1000:.1f} ms")
        return "rules", ruled
    ruled = ruled if ruled.strip() else text
    extra = max(len(ruled.split()) - LONG_WORDS, 0) * WAIT_PER_WORD_S
    deadline = started + max(MAX_WAIT_S, min(MAX_WAIT_S + extra, LONGEST_WAIT_S))
    try:
        model, final = ask_models(ruled, deadline, lambda answer: check_answer(answer, text, ruled, flags))
    except Exception as e:
        known = isinstance(e, ModelError)
        log(f"rules text after {now() - started:.2f} s for {','.join(flags)}:", e if known else describe(e))
        NOTICES.missed(e.kind if known else "unusable")
        return "partial", ruled
    log(f"{model.name} in {now() - started:.2f} s for {','.join(flags)}")
    NOTICES.cleaned(model)
    return model.name.lower(), final


def read_vocabulary():
    """The words in Hex's vocabulary. Raises when Hex does not give a list."""
    result = subprocess.run([HEX, "vocabulary", "list", "--json"], stdin=subprocess.DEVNULL,
                            capture_output=True, encoding="utf-8", errors="replace", timeout=10)
    if result.returncode:
        raise ValueError(f"hex ended with exit code {result.returncode}")
    reply = json.loads(result.stdout)
    entries = reply.get("entries") if isinstance(reply, dict) else None
    if not isinstance(entries, list):
        raise ValueError("no list of entries in hex's reply")
    words = set()
    for entry in entries:
        term = entry.get("term") if isinstance(entry, dict) else None
        if isinstance(term, str):
            words.update(w.lower() for w in re.findall(r"[A-Za-z']+", term))
    return words


def refresh_vocabulary():
    """Treat every word of Hex's vocabulary as spelled correctly, so names you
    taught Hex don't send a dictation to a model. When Hex does not answer, for
    example because it is still starting, the last list stays."""
    retry = VOCABULARY_RETRY_S
    while True:
        try:
            cleanup_rules.EXTRA_KNOWN = read_vocabulary()
            wait, retry = VOCABULARY_EVERY_S, VOCABULARY_RETRY_S
        except Exception as e:
            wait, retry = retry, min(retry * 2, VOCABULARY_EVERY_S)
            log(f"vocabulary not loaded: {e}. Next try in {wait} s")
        time.sleep(wait)


def read_hex_file(name):
    """One of the files in which Hex keeps its state, or {} when it is missing or odd, which Hex treats alike."""
    try:
        with open(os.path.join(HEX_SUPPORT, name)) as f:
            content = json.load(f)
    except (FileNotFoundError, ValueError):
        return {}
    return content if isinstance(content, dict) else {}


def approval_is_missing():
    """Does Hex wait until the person allows its config to run Open Mic? It then pastes the words uncleaned
    and says so only in its own window. None when its files do not tell, as while it is closed or starts."""
    status = read_hex_file("personal-commands.json")
    permissions, loaded = status.get("permissions"), status.get("transformations")
    if (status.get("hostState") != "active" or not isinstance(permissions, dict) or not permissions.get("hash")
            or not isinstance(loaded, list)):
        return None
    if not any(isinstance(entry, dict) and entry.get("id") == "open-mic" for entry in loaded):
        return None
    if '"open-mic"' not in json.dumps(read_hex_file("settings.json").get("dictation_processing")):
        return None  # Open Mic is switched off in Hex
    if read_hex_file("transform-trust.json").get("approved") == permissions["hash"]:
        return False
    # After a crash of Hex its file still says "active".
    if subprocess.run(HEX_RUNS, stdout=subprocess.DEVNULL, timeout=10).returncode != 0:
        return None
    # Hex may have changed its files while they were read here.
    return True if read_hex_file("personal-commands.json") == status else None


def watch_approval():
    """Tell the person when Hex waits for their approval, and again as long as it does."""
    told = last_error = None  # told: when, or None while nothing is missing
    while True:
        try:
            missing = approval_is_missing()
            if missing is False and told is not None:
                log("the Hex config is approved")
                told = None
            elif missing and (told is None or now() - told >= APPROVAL_AGAIN_S):
                log("the Hex config waits for approval, dictations are not cleaned")
                notify("Hex waits for your approval and pastes your words uncleaned. "
                       "Open Hex, choose Output, and allow the config.")
                told = now()
            last_error = None
        except Exception as e:
            if last_error != describe(e):  # once, not every round
                last_error = describe(e)
                log("cannot check the approval:", last_error)
        time.sleep(APPROVAL_CHECK_S)


def limit_log():
    """Empty the log once it is large. launchd only ever adds to it."""
    info = os.fstat(2)
    if stat.S_ISREG(info.st_mode) and info.st_size > MAX_LOG_BYTES:
        os.ftruncate(2, 0)
        os.lseek(2, 0, os.SEEK_SET)
        log("log emptied, it had grown to", info.st_size, "bytes")


def keep_fresh():
    """Background upkeep: warm workers, the user's word files and the log.
    Runs until the service ends, whatever goes wrong in one round."""
    last_error = {}
    jobs = [m.pool.fill for m in MODELS]
    while True:
        for job in jobs:
            try:
                job()
                last_error.pop(job, None)
            except Exception as e:
                if last_error.get(job) != describe(e):  # once, not every round
                    last_error[job] = describe(e)
                    log("upkeep failed:", describe(e))
        jobs = [m.pool.check for m in MODELS] + [cleanup_rules.refresh_words, limit_log]
        time.sleep(CHECK_EVERY_S)


class Handler(BaseHTTPRequestHandler):
    timeout = 5  # for each read and write, not for the models

    def do_POST(self):
        started = now()
        length = self.headers.get("content-length", "")
        length = int(length) if re.fullmatch(r"[0-9]{1,15}", length) else 0
        given = self.headers.get("authorization", "").encode("utf-8", "replace")
        if self.path != "/clean" or not hmac.compare_digest(given, f"Bearer {TOKEN}".encode()):
            return self._refuse(403, length)
        if length > MAX_BODY_BYTES:
            return self._refuse(413, length)
        try:
            body = self.rfile.read(length)
            text = body.decode("utf-8")
        except (socket.timeout, UnicodeDecodeError):
            return self._refuse(400)
        if len(body) < length or not text.strip():
            return self._refuse(400)
        source, final = clean(text, started)
        data = f"<final>{final}</final>".encode("utf-8", "replace")
        self.send_response(200)
        self.send_header("content-type", "text/plain; charset=utf-8")
        self.send_header("content-length", str(len(data)))
        self.send_header("x-open-mic-source", source)
        self.end_headers()
        self.wfile.write(data)

    def _refuse(self, status, unread=0):
        # Closing a connection with unread data would throw the answer away with it.
        unread = min(unread, 20 * MAX_BODY_BYTES)
        try:
            while unread > 0:
                data = self.rfile.read(min(unread, 65536))
                unread = unread - len(data) if data else 0
        except socket.timeout:
            pass
        log("refused a request with status", status)
        self.send_error(status)

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        error = sys.exc_info()[1]
        if isinstance(error, (ConnectionError, socket.timeout)):
            log("the client left before the answer")
        else:
            log("request failed:", describe(error))


def give_up(reason):
    log(reason)
    sys.exit(1)


def read_token():
    try:
        with open(TOKEN_FILE) as f:
            token = f.read().strip()
    except OSError as e:
        give_up(f"cannot read {TOKEN_FILE}: {e.strerror}. Run install.sh again")
    if not token:
        give_up(f"{TOKEN_FILE} is empty. Run install.sh again")
    return token


def main():
    global TOKEN
    log(f"Open Mic version {VERSION} starts")
    TOKEN = read_token()
    try:
        server = Server(("127.0.0.1", PORT), Handler)
    except OSError as e:
        give_up(f"cannot open port {PORT}: {e.strerror}")
    log(f"listening on 127.0.0.1:{PORT}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    in_background(keep_fresh)
    in_background(refresh_vocabulary)
    in_background(watch_approval)
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    for model in MODELS:
        model.pool.close()
    os._exit(0)  # do not wait for threads that are still talking to a model


if __name__ == "__main__":
    main()
