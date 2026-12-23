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
        except ModelError:
            pass  # logged by _back_off
        finally:
            with self.lock:
                self.starting -= 1
                if worker and not self.closed:
                    self.idle.append(worker)
                    worker = None
                    if replaces in self.idle:  # it may have been checked out meanwhile
                        self.idle.remove(replaces)
                        worker = replaces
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
        """Replace at most one idle worker, so the other stays warm meanwhile."""
        self._drop_unusable()
        with self.lock:
            full = len(self.idle) + self.starting >= self.size
            aging = next((w for w in self.idle if w.age() > REFRESH_AFTER_S), None)
            refresh = full and aging and now() >= self.retry_at and not self.closed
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
    before = [part for part in sentences(said) if not cleanup_rules.is_aside(part)]
    return len(before) <= (2 if command.group("two") else 1)


ANY_CUT = re.compile("|".join(p.pattern.replace("(?i)", "") for p in (cleanup_rules.CUT_THE_LAST, cleanup_rules.UNDO_THAT))
                     + rf"|\b(?:never ?mind(?: that| the last)?|(?:{TAKE_BACK}|{MAY_ASK}) that)\b"
                     + r"(?:(?<= that) (?:sentence|line|part|bit|word|paragraph|thing|one|point|item)\b)?", re.I)
SEVERAL = {"two": 2, "couple": 2, "three": 3, "few": 3}
# "Never mind the video and send it": the thing ends where the next clause starts.
NEVER_MIND_THE = re.compile(r"(?i)never ?mind ((?!(?:that|this|it|(?:the )?last)\b)(?P<the>(?:the|about|my|your|our|his|her|their) )?"
                            r"(?:(?!\b(?:and|but|so|because|then|please|let's|i|we|you|he|she|it|they)\b)[^,.;:!?])*)")
# "Never mind the second one": about something said before, in other words.
POINTS_BACK = re.compile(r"(?i)\b(?:ones?|parts?|bits?|things?|sentences?|lines?|rest|others?)\b")
# Words that do not show which sentence they come from: fillers, grammar, numbers (a model writes digits)
# and what people say while they correct themselves ("On second thought", "Let me start over").
NOT_TELLING = set("""
no oh wait okay ok actually sorry yeah yes alright right well oops hmm um uh so and but then now just like really
basically literally you know i mean hang on hold what the a an it is that to in at are was were be been he she we
they them him her me my your his our their this these those of for with by from as if or not do does did will would
can could have has had s t m re ll ve d there here
one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen
nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand first second third quarter half past
percent dollars number point dollar cents euro euros pound pounds o clock kilo kilos kilogram kilograms degrees am pm
let start over again think rephrase where saying thing thought changed mind wrong mistake don guess forget go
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


def telling_words(text):
    """The words that show which sentence they come from."""
    text = re.sub(r"\bmake (?:it|that) (?=\d|(?:%s)\b)" % "|".join(VALUES), "", text.lower())  # "scratch that, make it sixty"
    return set(re.findall(r"[^\W_]+", text)) - NOT_TELLING


# "Delete the last sentence, please.", "Delete the last sentence I just said."
OF_THE_COMMAND = re.compile(r"(?i)^\W*(?:(?:that )?(?:i|you) (?:just |have )?(?:said|dictated|recorded|wrote|mentioned)\b\W*)?"
                            r"(?:(?:please|thanks|thank you)\W*$)?")


def is_no_sentence(part):
    """"Oh, wait." or a remark on the words, which a command reaches past."""
    return cleanup_rules.may_be_aside(part) or bool(cleanup_rules.ONLY_LEAD_WORDS.fullmatch(part.strip(" .,!?…")))


def lost_sentence(final, ruled):
    """Is a sentence gone that no cut command can mean? A command takes back
    the clause before it in its own sentence, or else the sentence before."""
    stays = []  # [sentence, its telling words] of all that has to stay

    def keep(part):
        stays.append([part, telling_words(part)])

    def take_back(sentences_before):
        while stays and sentences_before:  # further than "Oh, wait." and "That's not what I meant."
            part, _ = stays.pop()
            sentences_before -= not is_no_sentence(part)

    after_a_cut = set()
    for sentence in sentences(ruled):
        cuts = list(ANY_CUT.finditer(sentence))
        if not cuts:
            keep(sentence)
            continue
        said_first = sentence[:cuts[0].start()]
        named = NEVER_MIND_THE.match(sentence, cuts[-1].start())
        gone = telling_words(named.group(1)) if named else set()
        if named:
            keep(said_first)
        about = next((entry for entry in reversed(stays) if entry[1] & gone), None)
        if named and not about and not named.group("the"):  # "Never mind, Tom knows", but "Never mind Rita"
            stays.pop()
            named = None
        if about:  # "Never mind the video": the last sentence about it goes, or its part about the video
            joined = re.search(r"(?i),|\b(?:and|or|because|since|while|when|if|so)\b", about[0].strip(" .,!?…"))
            about[1] = about[1] - gone if joined else set()
        elif named:
            stays.pop()
            if POINTS_BACK.search(named.group(1)):
                take_back(1)
            else:
                keep(said_first)
        elif len(telling_words(said_first)) < 2 or cleanup_rules.is_aside(said_first):
            several = re.search(rf"(?i)\b(?:({'|'.join(SEVERAL)})|(\d+))\b", cuts[0].group())
            take_back(1 if not several else int(several.group(2) or SEVERAL[(several.group(1) or "two").lower()]))
        after_a_cut |= {len(stays), len(stays) + 1}
        keep(OF_THE_COMMAND.sub("", sentence[named.end() if named else cuts[-1].end():]))
    # What people say about their own words does not have to stay.
    words = [set() if cleanup_rules.is_aside(part) or i in after_a_cut and cleanup_rules.may_be_aside(part) else telling
             for i, (part, telling) in enumerate(stays)]
    times = collections.Counter(word for telling in words for word in telling)
    # A word that two sentences have in common does not show that both are there.
    own = [{word for word in telling if times[word] == 1} for telling in words]
    kept = telling_words(final)
    return any(telling and not telling & kept for telling in own)


LAST_PART = re.compile(rf"(?i)\b{cleanup_rules.LAST_PART}\b")
VALUES = dict(cleanup_rules.NUMBERS)
VALUES.update((word, 13 + i) for i, word in enumerate("thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()))
VALUES.update((word, 20 + 10 * i) for i, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split()))
TIMES = {"hundred": 100, "thousand": 1000}


def numbers(text):
    """The numbers in a text, whether written "400" or "four hundred"."""
    found, total, last = set(), None, None  # total: the number so far, last: its last part
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text.lower())
    for token in re.findall(r"\d+|[^\W\d_]+", text) + [""]:
        value = int(token) if token.isdigit() else VALUES.get(token)
        if token in TIMES and total is not None:
            total = total // 1000 * 1000 + total % 1000 * TIMES[token] if token == "hundred" else total * 1000
            last = TIMES[token]
        elif value is not None and total is not None and value < last and last in range(20, 100, 10) and value < 10:
            total, last = total + value, value  # "twenty five"
        elif value is not None and total is not None and last in TIMES.values() and value < last:
            total, last = total + value, value  # "four hundred twenty"
        elif not (token == "and" and last in TIMES.values()):
            if total is not None:
                found.add(total)
            total = last = value
    return found


def half_cut(final, ruled):
    """"Delete the last sentence" is a command, and then it goes together with the sentence before it,
    or it is said to the reader, and then both stay. Is only one of the two gone, or a request to the reader?"""
    commands = list(cleanup_rules.CUT_THE_LAST.finditer(ruled))
    if len(commands) != 1:
        return False
    command = commands[0]
    verb = command.group()[:LAST_PART.search(command.group()).start()].strip()
    request = re.compile(rf"(?i)\b{re.escape(verb)} (?:it|that|this|the|my)\b")
    # Said in other words it is still there: "Delete the last line, no, the last paragraph."
    stays = any(0 < len(p.findall(ruled)) <= len(p.findall(final)) for p in (LAST_PART, request))
    if not stays and cleanup_rules.is_said_to_the_reader(ruled, command.start()):
        return True
    before = sentences(ruled[:command.start()])
    after = telling_words(ruled[command.end():])
    kept = telling_words(final)
    targets = []  # the words of the sentence before, and of the one before that when the first may be a remark
    while before:
        target = before.pop()
        own = telling_words(target) - telling_words(" ".join(before)) - after
        if own:
            targets.append((target, own))
        elif not stays and cleanup_rules.may_be_aside(target) and not cleanup_rules.is_aside(target):
            # "I'm really sorry." may be the sentence that was meant
            if " ".join(re.findall(r"\w+", target.lower())) not in " ".join(re.findall(r"\w+", final.lower())):
                return False
        if not is_no_sentence(target):
            break
    if stays:
        return any(not own & kept for _, own in targets)
    # One sentence less than without the command: it was put into another one, as in "at three", "It's at three thirty".
    without = sentences(ruled[:command.start()] + ruled[command.end():])
    if len(sentences(final)) < len([part for part in without if telling_words(part) or numbers(part)]):
        return False
    # "I'll come at five with Anna. Remove the last bit.": a part of the sentence may stay, or get another number.
    return bool(targets) and all(own <= kept and numbers(target) <= numbers(final) for target, own in targets)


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
    if "ambiguous-cut" not in flags:  # only a cut may remove most of it
        words = len(ruled.split())
        if words >= 12 and len(final.split()) * 3 < words:
            raise ModelError("unusable", "most of the dictation is missing")
    elif lost_sentence(final, ruled):
        raise ModelError("unusable", "a sentence is missing that was not cut")
    if half_cut(final, ruled):
        raise ModelError("unusable", "a request is gone, or only the command, or only the sentence before it")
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
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    for model in MODELS:
        model.pool.close()
    os._exit(0)  # do not wait for threads that are still talking to a model


if __name__ == "__main__":
    main()
