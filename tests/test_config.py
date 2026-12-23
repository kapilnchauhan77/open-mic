"""templates/hex.config.ts, run for real in Node with small stand-ins for Hex.

The stand-ins follow https://anoma.ly/hex/docs/transforms: execFile takes an
`input` option, and Hex ends every program a transform started as soon as the
transform finishes. The service is a small HTTP server that fails on demand.
osascript is replaced by a script that records the notification.

Run from the repository root: python3 -m unittest discover -s tests
"""
import http.server
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest

import test_server

ROOT = test_server.ROOT
NODE = next((p for p in (shutil.which("node"), "/opt/homebrew/bin/node", "/usr/local/bin/node")
             if p and os.path.exists(p)), None)
FLAGGED = "It was like really slow."
RULED = "Um, can you check the the logs please?"
RULES_LIMIT = "const RULES_LIMIT = 3000"

RUNNER = r"""
import { registerHooks } from "node:module"
import { pathToFileURL } from "node:url"
const [config, steps] = process.argv.slice(2)
registerHooks({
  resolve(name, context, next) {
    const here = (file) => ({ url: new URL(file, import.meta.url).href, format: "module", shortCircuit: true })
    if (name === "@hex/commands") return here("./commands.mjs")
    if (name === "node:child_process" && context.parentURL?.endsWith(".ts")) return here("./child_process.mjs")
    return next(name, context)
  },
})
const { programs, endAll } = await import("./child_process.mjs")
const { "open-mic": step } = (await import(pathToFileURL(config).href)).default.transformations
const realNow = Date.now
console.log = () => {}
const results = []
for (const { text, later = 0 } of JSON.parse(steps)) {
  Date.now = () => realNow() + later
  const started = performance.now()
  const result = {}
  try {
    result.pasted = await step.transform(text, { source: "dictation" })
  } catch (error) {
    result.error = String(error)
  }
  result.seconds = (performance.now() - started) / 1000
  endAll()
  result.programs = programs.splice(0)
  results.push(result)
}
process.stdout.write(JSON.stringify({ timeout: step.timeout, results }), () => process.exit(0))
"""

COMMANDS = "export const defineHexConfig = (config) => config\n"

CHILD_PROCESS = r"""
import { spawn } from "node:child_process"
import { promisify } from "node:util"
export const programs = []
const running = new Set()
const end = (child) => { try { process.kill(-child.pid, "SIGTERM") } catch {} }
export const endAll = () => running.forEach(end)

export function execFile(file, args, options, callback) {
  programs.push(file.split("/").pop())
  const real = file === "/usr/bin/osascript" ? process.env.TEST_OSASCRIPT : file
  const child = spawn(real, args, { detached: true, env: { PATH: "/usr/bin:/bin", HOME: process.env.HOME } })
  running.add(child)
  let stdout = "", stderr = "", killed = false
  const timer = options.timeout && setTimeout(() => { killed = true; end(child) }, options.timeout)
  const finish = (error) => { clearTimeout(timer); running.delete(child); callback(error, stdout, stderr) }
  child.stdout.on("data", (data) => (stdout += data))
  child.stderr.on("data", (data) => (stderr += data))
  child.stdin.on("error", () => {})
  child.stdin.end(options.input ?? "")
  child.on("error", (error) => finish(error))
  child.on("close", (code, signal) => {
    if (code === 0) return finish(null)
    const error = new Error(`Command failed: ${[file, ...args].join(" ")}\n${stderr}`)
    finish(Object.assign(error, { code, signal, killed }))
  })
}
execFile[promisify.custom] = (...args) => new Promise((resolve, reject) => {
  execFile(...args, (error, stdout, stderr) =>
    error ? reject(Object.assign(error, { stdout, stderr })) : resolve({ stdout, stderr }))
})
"""

# Follows the command line of cleanup_rules.py: text in, one JSON object out.
RULES = """
import json, os, sys, time
text = sys.stdin.buffer.read().decode("utf-8")
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules-plan")) as f:
    plan = f.read()
if plan == "crash":
    raise KeyError(text)
if plan == "hang":
    time.sleep(60)
if plan == "junk":
    print("not json", text)
else:
    print(json.dumps({"text": "" if "nothing" in plan else "RULES: " + text, "flags": ["other"] if "flags" in plan else []}))
"""

OSASCRIPT = """#!/bin/bash
sleep 0.3
printf '%s\\n' "$*" >> "$HOME/notices"
"""


def setUpModule():
    if NODE is None:
        raise unittest.SkipTest("node was not found, so the Hex config was NOT tested. Install Node 22.18 or newer.")
    version = subprocess.run([NODE, "--version"], capture_output=True, text=True).stdout.strip()
    if tuple(int(n) for n in version.lstrip("v").split(".")[:2]) < (22, 18):
        raise RuntimeError(f"{NODE} is {version}. The Hex config test needs Node 22.18 or newer.")


class StandInService(http.server.BaseHTTPRequestHandler):
    """Answers as the test's `answer(handler, body)` says and records what it got."""

    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"])).decode()
        self.server.got.append((dict((k.lower(), v) for k, v in self.headers.items()), body))
        self.server.answer(self, body)

    def log_message(self, *a):
        pass


def says(text, status=200):
    def answer(handler, body):
        data = text.replace("{text}", body).encode()
        handler.send_response(status)
        handler.send_header("content-length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)
    return answer


def resets(after=0.0):
    def answer(handler, body):
        handler.wfile.write(b"HTTP/1.0 200 OK\r\ncontent-length: 500\r\n\r\n<final>half")
        time.sleep(after)
        handler.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        handler.connection.shutdown(socket.SHUT_RDWR)
    return answer


class Config(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="open mic "))
        self.addCleanup(shutil.rmtree, self.home, True)
        for name, text in (("run.mjs", RUNNER), ("commands.mjs", COMMANDS), ("child_process.mjs", CHILD_PROCESS),
                           ("rules.py", RULES), ("osascript", OSASCRIPT)):
            with open(os.path.join(self.home, name), "w") as f:
                f.write(text)
        os.chmod(os.path.join(self.home, "osascript"), 0o755)
        self.rules("fine")
        self.rules_limit = RULES_LIMIT
        self.values = dict(SERVICE=self.unused(), TOKEN="t0k3n",
                           RULES_FILE=os.path.join(self.home, "rules.py"))

    def unused(self):
        return f"http://127.0.0.1:{test_server.free_port()}/clean"

    def rules(self, plan):
        with open(os.path.join(self.home, "rules-plan"), "w") as f:
            f.write(plan)

    def service(self, answer):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StandInService)
        server.answer, server.got = answer, []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.values["SERVICE"] = f"http://127.0.0.1:{server.server_address[1]}/clean"
        return server

    def run_all(self, *steps):
        """Run each {"text": ...} through one loaded config, as Hex does."""
        with open(os.path.join(ROOT, "templates", "hex.config.ts")) as f:
            config = f.read()
        for name, value in self.values.items():
            self.assertIn(f"__{name}__", config)
            config = config.replace(f"__{name}__", json.dumps(value))
        self.assertIn(RULES_LIMIT, config)
        config = config.replace(RULES_LIMIT, self.rules_limit)
        path = os.path.join(self.home, "hex.config.ts")
        with open(path, "w") as f:
            f.write(config)
        env = {"HOME": self.home, "PATH": "/usr/bin:/bin", "TEST_OSASCRIPT": os.path.join(self.home, "osascript")}
        done = subprocess.run([NODE, os.path.join(self.home, "run.mjs"), path, json.dumps(steps)],
                              env=env, capture_output=True, text=True, timeout=180)
        self.assertEqual(done.returncode, 0, done.stderr)
        output = json.loads(done.stdout)
        self.assertEqual(output["timeout"], 9000)
        return output["results"]

    def dictate(self, text):
        return self.run_all({"text": text})[0]

    def notices(self):
        try:
            with open(os.path.join(self.home, "notices")) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def test_the_service_answer_is_pasted(self):
        service = self.service(says("<final>\nSaid: {text}\n</final>\n"))
        text = "Café “quotes”\nand a line."
        result = self.dictate(text)
        self.assertEqual(result["pasted"], "Said: " + text)
        self.assertEqual(result["programs"], [])
        headers, body = service.got[0]
        self.assertEqual(body, text)
        self.assertEqual(headers["authorization"], "Bearer t0k3n")

    def test_blank_text_is_left_alone(self):
        self.assertEqual(self.dictate(" \n")["pasted"], " \n")

    def test_an_empty_answer_from_the_service_pastes_nothing(self):
        self.service(says("<final></final>"))
        result = self.dictate("The page is confusing. Cut that.")
        self.assertEqual((result["pasted"], result["programs"]), ("", []))

    def test_text_that_names_the_tags_is_pasted_whole(self):
        self.service(says("<final>Wrap it in <final> and </final> tags, then deploy it.</final>"))
        self.assertEqual(self.dictate(FLAGGED)["pasted"], "Wrap it in <final> and </final> tags, then deploy it.")

    def test_a_service_that_does_not_answer_costs_a_few_seconds_at_most(self):
        for name, answer in (("hang", lambda handler, body: time.sleep(25)), ("half an answer", resets(after=25))):
            with self.subTest(name):
                self.service(answer)
                result = self.dictate(FLAGGED)
                self.assertEqual(result["pasted"], "RULES: " + FLAGGED)
                self.assertLess(result["seconds"], 7.5)

    def test_the_service_gets_more_time_than_it_ever_takes(self):
        with open(os.path.join(ROOT, "templates", "hex.config.ts")) as f:
            limit = int(re.search(r"SERVICE_LIMIT = (\d+)", f.read())[1])
        self.assertGreaterEqual(limit, test_server.load_service().LONGEST_WAIT_S * 1000 + 500)

    def test_without_the_service_the_rules_run_here_and_nothing_is_sent(self):
        broken = {"refused": None, "403": says("no", 403), "500": says("no", 500), "404": says("no", 404),
                  "reset": resets(), "no block": says("Hello."), "empty body": says(""),
                  "two blocks": says("<final>The launch is on Monday.</final>\n<final>Priya owns it.</final>")}
        for name, answer in broken.items():
            with self.subTest(name):
                if answer:
                    self.service(answer)
                result = self.dictate(RULED)
                self.assertEqual(result["pasted"], "RULES: " + RULED)
                self.assertEqual(sorted(result["programs"]), ["osascript", "python3"])

    def test_the_local_rules_may_paste_nothing(self):
        self.rules("nothing")
        self.assertEqual(self.dictate("Um.")["pasted"], "")

    def test_flagged_text_is_pasted_as_the_rules_left_it(self):
        self.rules("flags")
        self.assertEqual(self.dictate(FLAGGED)["pasted"], "RULES: " + FLAGGED)

    def test_flagged_text_is_never_lost(self):
        self.rules("flags nothing")
        self.assertEqual(self.dictate(FLAGGED)["pasted"], FLAGGED)

    def test_when_everything_fails_hex_gets_an_error_without_the_dictation(self):
        for plan in ("crash", "junk", "hang"):
            with self.subTest(plan):
                self.rules(plan)
                result = self.dictate(FLAGGED)
                self.assertIn("neither the Open Mic service nor the local rules answered", result["error"])
                self.assertNotIn("slow", result["error"])

    def test_everything_together_stays_under_hexs_limit(self):
        self.service(lambda handler, body: time.sleep(25))
        self.rules("hang")
        self.assertLess(self.dictate(FLAGGED)["seconds"], 8.5)

    def test_the_person_is_told_once_in_ten_minutes(self):
        results = self.run_all({"text": RULED}, {"text": RULED}, {"text": RULED, "later": 9 * 60000},
                               {"text": RULED, "later": 11 * 60000})
        self.assertEqual([r["pasted"] for r in results], ["RULES: " + RULED] * 4)
        self.assertEqual(["osascript" in r["programs"] for r in results], [True, False, False, True])
        self.assertEqual(len(self.notices()), 2)  # shown, although Hex ends programs with the transform
        self.assertIn("The Open Mic service is not working", self.notices()[0])

    def test_with_the_real_rules_and_no_service(self):
        folder = os.path.join(self.home, "hex")
        shutil.copytree(os.path.join(ROOT, "src"), folder, ignore=shutil.ignore_patterns("__pycache__"))
        self.values["RULES_FILE"] = os.path.join(folder, "cleanup_rules.py")
        # The rules start in about 0.7 s, but not on a Mac that is busy with other tests. What happens
        # after the 3 s is tested above.
        self.rules_limit = "const RULES_LIMIT = 60000"
        ruled, flagged = self.run_all({"text": RULED}, {"text": FLAGGED})
        self.assertEqual(ruled.get("pasted"), "Can you check the logs please?", ruled)
        self.assertEqual(flagged.get("pasted"), FLAGGED, flagged)

    def test_with_the_real_service(self):
        service = test_server.Service(constants={"MAX_WAIT_S": 3, "LONGEST_WAIT_S": 3})
        self.addCleanup(service.stop)
        service.wait_until_ready()
        self.values["SERVICE"] = f"http://127.0.0.1:{service.port}/clean"
        ruled, flagged = self.run_all({"text": RULED}, {"text": FLAGGED})
        self.assertEqual(ruled["pasted"], "Can you check the logs please?")
        self.assertEqual(flagged["pasted"], f"CLAUDE: {FLAGGED}")
        service.plan(answer="refuse", text="You've hit your weekly limit")
        result = self.dictate(FLAGGED)  # the service's own answer: nothing is asked a second time
        self.assertEqual((result["pasted"], result["programs"]), (FLAGGED, []))


if __name__ == "__main__":
    unittest.main()
