#!/usr/bin/python3
"""Benchmark the rules and the service, without calling the real Claude.

    /usr/bin/python3 bench/benchmark.py                 this checkout
    /usr/bin/python3 bench/benchmark.py --src OTHER/src  another version, to compare

Rules are timed in CPU time (best of several runs), so a busy Mac does not
distort them. The service part uses a stand-in claude that starts in 1.5 s and
answers in 0.8 s, close to the real one, so it shows waiting caused by the
service itself. The outage part makes the stand-in hang or refuse, and shows how
long a person waits and who answers ("partial" is the text of the rules), with and
without a stand-in codex (starts in 0.8 s, answers in 1.2 s). Those numbers are
wall-clock time.
"""
import argparse
import json
import os
import resource
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

PARAGRAPH = ("We finished the migration yesterday, um, and the dashboards look fine. Please check the "
             "the error rates this afternoon and tell the team if anything looks wrong. ")
TEXTS = {
    "short (7 words)": "Um, can you check the the logs?",
    "medium (27 words)": PARAGRAPH,
    "long (270 words)": PARAGRAPH * 10,
    "very long (2,700 words)": PARAGRAPH * 100,
    "many cuts (200)": "Ship it Monday. Cut that. " * 200,
    "many numbers (1,000)": "one two three four five " * 200,
    "many commas (2,000)": "well, " * 2000,
    "many spaces (500)": "well" + " " * 500 + "done",
    "one long word (5,000)": "a" * 5000,
    "many apostrophes (2,000)": "a'" * 2000,
}

FAKE_CLAUDE = """#!/usr/bin/python3
import json, os, re, sys, time
time.sleep(1.5)
for line in sys.stdin:
    message = json.loads(line)
    if message["type"] == "control_request":
        print(json.dumps({"type": "control_response"}), flush=True)
        continue
    text = re.sub(r"</?transcript>", "", message["message"]["content"]).strip()
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "claude-mode")) as f:
        mode = f.read()
    if mode == "hang":
        time.sleep(600)
    if mode == "refuse":
        print(json.dumps({"type": "result", "is_error": True, "result": "You've hit your weekly limit"}), flush=True)
        continue
    time.sleep(0.8)
    print(json.dumps({"type": "result", "is_error": False, "result": f"<final>{text}</final>"}), flush=True)
"""
FAKE_CODEX = """#!/usr/bin/python3
import json, re, sys, time
time.sleep(0.8)
def say(**message):
    print(json.dumps(message), flush=True)
for line in sys.stdin:
    message = json.loads(line)
    if "id" in message:
        say(id=message["id"], result={"thread": {"id": "t"}})
    if message["method"] == "turn/start":
        time.sleep(1.2)
        text = re.sub(r"</?transcript>", "", message["params"]["input"][0]["text"]).strip()
        say(method="item/completed", params={"item": {"type": "agentMessage", "text": f"<final>{text}</final>"}})
        say(method="turn/completed", params={"turn": {"status": "completed"}})
"""
FAKE_HEX = "#!/bin/bash\necho '{\"entries\": []}'\n"


def bench_rules(src):
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    started = time.process_time()
    sys.path.insert(0, src)
    import cleanup_rules
    load = (time.process_time() - started) * 1000
    memory = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1e6
    print(f"rules load: {load:.0f} ms CPU, {memory:.0f} MB")
    print(f"\n{'rules, CPU ms':<28}{'best':>10}")
    for name, text in TEXTS.items():
        times = []
        for _ in range(3 if len(text) > 4000 else 50):
            started = time.process_time()
            cleanup_rules.clean(text)
            times.append((time.process_time() - started) * 1000)
            if times[-1] > 5000:
                break
        print(f"{name:<28}{min(times):>10.2f}")


class Service:
    """The service of `src` in a folder of its own, with stand-ins for the commands it uses."""

    def __init__(self, src, codex):
        self.folder = tempfile.mkdtemp()
        for name in os.listdir(src):
            if os.path.isfile(os.path.join(src, name)):
                shutil.copy(os.path.join(src, name), self.folder)
        for name, text in (("cleanup-token", "t"), ("claude", FAKE_CLAUDE), ("codex", FAKE_CODEX), ("hex", FAKE_HEX)):
            self.write(name, text)
            os.chmod(os.path.join(self.folder, name), 0o755)
        self.claude("answer")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        env = dict(os.environ, OPEN_MIC_DIR=self.folder, OPEN_MIC_PORT=str(self.port),
                   OPEN_MIC_CLAUDE=os.path.join(self.folder, "claude"), OPEN_MIC_HEX=os.path.join(self.folder, "hex"),
                   OPEN_MIC_CODEX=os.path.join(self.folder, "codex") if codex else "off",
                   OPEN_MIC_NOTIFIER="off", PATH=self.folder + ":/usr/bin:/bin", HOME=self.folder)
        launched = time.time()
        self.process = subprocess.Popen(["/usr/bin/python3", os.path.join(self.folder, "open-mic-server.py")],
                                        env=env, stderr=subprocess.DEVNULL)
        while True:
            try:
                self.send("Hello there.")
                break
            except OSError:
                time.sleep(0.02)
        self.ready_after = time.time() - launched

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.process.terminate()
        self.process.wait(10)
        shutil.rmtree(self.folder, ignore_errors=True)

    def write(self, name, text):
        with open(os.path.join(self.folder, name), "w") as f:
            f.write(text)

    def claude(self, mode):
        self.write("claude-mode", mode)

    def send(self, text):
        """(seconds, answer) for one dictation."""
        started = time.time()
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/clean", data=text.encode(), headers={
            "authorization": "Bearer t"})
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:
                reply.read()
                answer = reply.headers.get("x-open-mic-source") or "200"
        except urllib.error.HTTPError as e:
            answer = str(e.code)
        return time.time() - started, answer


FLAGGED = "It was like really slow."
WARM_S = 4  # by then both stand-ins have started


def bench_healthy(src):
    with Service(src, codex=True) as service:
        print(f"service ready after {service.ready_after:.2f} s")
        time.sleep(WARM_S)
        rules = sorted(service.send("Can you check the logs?")[0] for _ in range(100))
        print(f"rules request: median {rules[50] * 1000:.1f} ms, best {rules[0] * 1000:.1f} ms")
        print("4 flagged requests in a row: ", show([service.send(FLAGGED) for _ in range(4)]))
        time.sleep(WARM_S)
        results = []
        threads = [threading.Thread(target=lambda: results.append(service.send(FLAGGED))) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        print("2 flagged requests at once:  ", show(results))


def bench_outage(src, codex, mode):
    """Each outage gets a service that has not seen a failure yet."""
    with Service(src, codex) as service:
        service.claude(mode)
        time.sleep(WARM_S)
        print(f"{mode:<8}{'with Codex' if codex else 'no Codex':<12}", show([service.send(FLAGGED) for _ in range(5)]),
              "| rules only:", f"{service.send('Can you check the logs?')[0] * 1000:.0f} ms")


def show(results):
    return "  ".join(f"{seconds:.2f} s {answer}" for seconds, answer in results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", default=os.path.join(ROOT, "src"))
    parser.add_argument("--rules-only", action="store_true")
    args = parser.parse_args()
    bench_rules(os.path.abspath(args.src))
    if not args.rules_only:
        src = os.path.abspath(args.src)
        print("\nservice, Claude healthy")
        bench_healthy(src)
        print("\nservice, Claude failing: 5 flagged requests in a row")
        for mode in ("refuse", "hang"):
            for codex in (True, False):
                bench_outage(src, codex, mode)
