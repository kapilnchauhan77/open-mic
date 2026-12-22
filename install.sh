#!/bin/bash
# Open Mic installer for Hex on macOS.
#
#   ./install.sh                 install into ~/.config/hex and start the service
#   ./install.sh --no-service    install files only (no launchd job, no Hex settings change)
#   ./install.sh --help          show this text
#
# Environment overrides:
#   OPEN_MIC_PORT     port of the local service (default: the installed one, else 47821)
#   OPEN_MIC_CLAUDE   path to the claude command (default: the installed one, else the one on PATH)
#   OPEN_MIC_CODEX    the same for codex, or "off" to never use Codex
#   OPEN_MIC_DIR      another folder for the files, only with --no-service
#
# Everything is checked before anything is changed. The Hex config is written last,
# once the service answers, so a failed install never breaks a config that worked.
set -euo pipefail

say_step() { printf '\n==> %s\n' "$1"; }
warn() { printf '\nWarning: %s\n' "$1" >&2; }
fail() { printf 'Error: %s\n' "$1" >&2; exit 1; }

SERVICE=1
for argument in "$@"; do
  case "$argument" in
    --no-service) SERVICE=0 ;;
    -h|--help) sed -n '2,/^#   OPEN_MIC_DIR/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) fail "Unknown argument: $argument. Run ./install.sh --help to see what it accepts." ;;
  esac
done

HERE="$(cd "$(dirname "$0")" && pwd)"
HEX_DIR="$HOME/.config/hex"  # the only folder Hex reads its config from
DIR="${OPEN_MIC_DIR:-$HEX_DIR}"
LABEL="com.openmic.cleanup"
JOB="gui/$(id -u)/$LABEL"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/open-mic.log"
PROGRAM_FILES="cleanup_rules.py cleanup-prompt.txt open-mic-server.py base-words.txt"

# ---------------------------------------------------------------- checks

[ "$(uname)" = "Darwin" ] || fail "Open Mic runs on macOS only."
# /usr/bin/python3 exists on every Mac, but only works once the command line tools are installed.
xcode-select -p > /dev/null 2>&1 && /usr/bin/python3 -c 'pass' 2> /dev/null \
  || fail "Python is not set up. Install the Xcode command line tools first: xcode-select --install"

if [ "$SERVICE" = 1 ] && [ -n "${OPEN_MIC_DIR:-}" ]; then
  fail "OPEN_MIC_DIR works only with --no-service, because Hex reads its config only from $HEX_DIR."
fi

# Links are not resolved: ~/.local/bin/claude is a link that claude updates move.
absolute() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$PWD" "$1" ;; esac; }
DIR="$(absolute "$DIR")"
CONFIG="$DIR/hex.config.ts"
HASH_FILE="$DIR/.open-mic-config.sha256"  # of the config as Open Mic wrote it
APPROVE_FILE="$DIR/.open-mic-approve"     # exists until the person has read that Hex needs an approval
INSTALL="$(printf '%q' "$HERE/install.sh")"  # for printed commands, so a path with a space works

WORK="$(mktemp -d)"  # private scratch folder, removed by on_exit
UNDO=0
FINISHED=0
on_exit() {
  local status=$?
  trap '' INT TERM HUP  # a second Ctrl-C must not stop the undo halfway
  set +e
  [ "$UNDO" = 1 ] && undo
  # Every ending says it, also Ctrl-C and errors, because an unapproved config cleans nothing.
  if [ -f "$APPROVE_FILE" ]; then
    [ "$status" = 0 ] || exec >&2
    if [ "$FINISHED" = 1 ]; then
      approval_step "One step left, before you test:" && rm -f "$APPROVE_FILE"
    else
      approval_step "Still to do:"
    fi
  fi
  rm -rf "$WORK"
  exit "$status"
}
trap on_exit EXIT
trap 'exit 130' INT TERM HUP

approval_step() {
  cat <<TEXT

$1 open Hex, go to the Output pane and approve the Open Mic config.
Until you do, Hex pastes your words uncleaned. It asks because the config runs programs
on your Mac: the local service and its rules.
TEXT
}

# Hex asks about a config it has not seen, or has not used until now. It never reads another folder.
needs_approval() { if [ "$DIR" -ef "$HEX_DIR" ]; then : > "$APPROVE_FILE"; fi; }

valid_port() { [[ "$1" =~ ^[1-9][0-9]{3,4}$ ]] && [ "$1" -ge 1024 ] && [ "$1" -le 65535 ]; }

# An update keeps the choices of the installed service unless a variable replaces them.
installed() {
  [ ! -f "$PLIST" ] || /usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:$1" "$PLIST" 2> /dev/null || true
}
is_program() { [ -f "$1" ] && [ -x "$1" ]; }

OLD_PORT="$(installed OPEN_MIC_PORT)"
valid_port "$OLD_PORT" || OLD_PORT=""
PORT="${OPEN_MIC_PORT:-${OLD_PORT:-47821}}"
valid_port "$PORT" || fail "OPEN_MIC_PORT must be a number from 1024 to 65535, not $PORT."

CLAUDE="${OPEN_MIC_CLAUDE:-$(installed OPEN_MIC_CLAUDE)}"
[ -n "${OPEN_MIC_CLAUDE:-}" ] || is_program "$CLAUDE" || CLAUDE="$(type -P claude || true)"
CLAUDE="$(absolute "${CLAUDE:-$HOME/.local/bin/claude}")"
if ! is_program "$CLAUDE"; then
  [ -z "${OPEN_MIC_CLAUDE:-}" ] || fail "OPEN_MIC_CLAUDE is not a program: $CLAUDE"
  fail "Claude Code (the claude command) was not found. Install it and sign in first: https://claude.com/claude-code"
fi
# Codex steps in while Claude cannot answer. It is optional, and a choice made with
# OPEN_MIC_CODEX=off stays until OPEN_MIC_CODEX is set again.
CODEX="${OPEN_MIC_CODEX:-$(installed OPEN_MIC_CODEX)}"
[ -n "${OPEN_MIC_CODEX:-}" ] || [ "$CODEX" = off ] || is_program "$CODEX" || CODEX="$(type -P codex || true)"
CODEX_FOUND=0
case "$CODEX" in
  "") CODEX_NOTE="not found. If you install it later, run $INSTALL again." ;;
  off) CODEX_NOTE="off." ;;
  *)
    CODEX="$(absolute "$CODEX")"
    is_program "$CODEX" || fail "OPEN_MIC_CODEX is not a program: $CODEX"
    CODEX_FOUND=1
    CODEX_NOTE="$CODEX" ;;
esac
# A command installed with npm needs node, which launchd would not find by itself.
NODE="$(type -P node || true)"
WORKER_PATH="$(installed OPEN_MIC_PATH)"
[ -x "$WORKER_PATH/node" ] || WORKER_PATH=""
[ -z "$NODE" ] || WORKER_PATH="$(absolute "$(dirname "$NODE")")"

# The command for another try. It repeats what was chosen for this run, because a first
# install that fails keeps nothing, and without OPEN_MIC_CODEX=off the next one would use Codex.
RETRY=""
for name in OPEN_MIC_DIR OPEN_MIC_PORT OPEN_MIC_CLAUDE OPEN_MIC_CODEX; do
  [ -z "${!name:-}" ] || RETRY="$RETRY$name=$(printf '%q' "${!name}") "
done
RETRY="$RETRY$INSTALL"
[ "$SERVICE" = 1 ] || RETRY="$RETRY --no-service"

HEX="$(type -P hex || true)"
[ -z "$HEX" ] && [ -x /Applications/Hex.app/Contents/MacOS/hex ] && HEX=/Applications/Hex.app/Contents/MacOS/hex
[ -n "$HEX" ] || fail "Hex was not found. Install it first: https://github.com/anomalyco/hex"
HEX="$(absolute "$HEX")"
echo "Commands in use: claude is $CLAUDE, codex is $CODEX_NOTE"

# Save Hex's default mode and its other modes for hex_settings to read.
read_hex() {
  "$HEX" settings get dictation_processing.default_mode --json > "$WORK/default_mode.json" 2> /dev/null \
    && "$HEX" settings get dictation_processing.modes --json > "$WORK/modes.json" 2> /dev/null \
    && hex_settings custom > /dev/null 2>&1
}

# Usage: hex_settings <question>
#   custom      ids of selected transformations that Hex and Open Mic do not provide
#   add         the default mode with open-mic first, or nothing if it is already on
#   undone      Hex's own steps that run before open-mic in the default mode
#   without     names of the modes that do not use open-mic
#   rewriting   "yes" if Hex's own AI rewrite is on
hex_settings() {
  /usr/bin/python3 - "$1" "$WORK/default_mode.json" "$WORK/modes.json" <<'PY'
import json, sys

def setting(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["settings"][0]["value"]

def steps(mode):
    return mode.get("transformations") or []

question, default, modes = sys.argv[1], setting(sys.argv[2]), setting(sys.argv[3])
hexs_own = {"lowercase", "spongebob-case", "no-trailing-punctuation"}
if question == "custom":
    selected = [step for mode in [default] + modes for step in steps(mode)]
    print("\n".join(s for s in dict.fromkeys(selected) if s not in hexs_own | {"open-mic"}))
elif question == "add" and "open-mic" not in steps(default):
    # First, so that the user's own steps, such as "No final period", have the last word.
    default["transformations"] = ["open-mic"] + steps(default)
    print(json.dumps(default))
elif question == "undone" and "open-mic" in steps(default):
    before = steps(default)[:steps(default).index("open-mic")]
    print(", ".join(s for s in before if s in hexs_own))
elif question == "without":
    print(", ".join(m.get("name") or "(no name)" for m in modes if "open-mic" not in steps(m)))
elif question == "rewriting" and (default.get("post_processing") or {}).get("enabled"):
    print("yes")
PY
}

HEX_READ=1
read_hex || HEX_READ=0
if [ "$SERVICE" = 1 ] && [ "$HEX_READ" = 0 ]; then
  fail "Hex did not answer. Open Hex, finish its setup, then run $RETRY
Nothing was changed."
fi

# Fill a template with values escaped for the file's language, so any path works.
# Usage: render <template> <output> <format: ts|xml> NAME=value...
render() {
  local template="$1" output="$2" format="$3"; shift 3
  /usr/bin/python3 - "$template" "$output" "$format" "$@" <<'PY'
import json, os, re, sys
from xml.sax.saxutils import escape
template, output, fmt, pairs = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
values = dict(pair.split("=", 1) for pair in pairs)

def fill(match):
    if match[1] not in values:
        sys.exit(f"unfilled placeholder {match[0]} in {template}")
    value = values[match[1]]
    return json.dumps(value) if fmt == "ts" else escape(value)

with open(template, encoding="utf-8") as f:
    # One pass, so a path that looks like a placeholder is written as it is.
    text = re.sub(r"__([A-Z]+(?:_[A-Z]+)*)__", fill, f.read())
tmp = output + ".tmp"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write(text)
os.chmod(tmp, 0o600)
os.replace(tmp, output)  # the old file, and its permissions, are replaced as a whole
PY
}

# The token only lets local apps call the service. It is generated here and never shipped.
TOKEN="$(cat "$DIR/cleanup-token" 2> /dev/null || true)"
[ -n "$TOKEN" ] || TOKEN="$(/usr/bin/python3 -c 'import secrets; print(secrets.token_hex(16))')"
SERVICE_URL="http://127.0.0.1:$PORT/clean"
render "$HERE/templates/hex.config.ts" "$WORK/hex.config.ts" ts \
  "SERVICE=$SERVICE_URL" "TOKEN=$TOKEN" "RULES_FILE=$DIR/cleanup_rules.py"

exists() { [ -e "$1" ] || [ -L "$1" ]; }  # a link counts even if its target is gone
hash_of() { shasum -a 256 < "$1" | cut -d' ' -f1; }
is_open_mics() { grep -q 'Written by Open Mic' "$1"; }
was_written_last() { [ "$(cat "$HASH_FILE" 2> /dev/null || true)" = "$(hash_of "$1")" ]; }

# Does the installed config still have every line of the new one, in the same order?
only_lines_were_added() {
  /usr/bin/python3 - "$WORK/hex.config.ts" "$CONFIG" <<'PY'
import sys
new, installed = [open(path, encoding="utf-8", errors="replace").read().splitlines() for path in sys.argv[1:]]
rest = iter(installed)
sys.exit(0 if all(line in rest for line in new) else 1)  # each search goes on after the last match
PY
}

# If this version writes the same config as the last one, lines that were added since are the
# person's own, and stay. If a line of Open Mic is gone or different, the config is replaced,
# because it may be damaged or from another version.
KEEP_CONFIG=0
if [ -f "$CONFIG" ] && ! exists "$DIR/hex.config.js" && was_written_last "$WORK/hex.config.ts" \
   && ! was_written_last "$CONFIG" && only_lines_were_added; then
  KEEP_CONFIG=1
fi

# Hex loads one config file, and rejects every transformation of a mode when one of
# them is missing. So replacing a config that provides a selected one would leave
# all dictations uncleaned.
provided_by_the_user() {  # is transformation $1 in the person's config?
  if [ -f "$DIR/hex.config.js" ]; then return 0; fi
  [ -f "$CONFIG" ] || return 1
  is_open_mics "$CONFIG" || return 0
  ! was_written_last "$CONFIG" && grep -qwF -- "$1" "$CONFIG"
}
LOST=""     # selected, and gone once the config is replaced
MISSING=""  # selected, but not provided by any config even now
if [ "$HEX_READ" = 1 ] && [ "$DIR" = "$HEX_DIR" ]; then
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    if ! provided_by_the_user "$id"; then
      MISSING="$MISSING${MISSING:+, }$id"
    elif [ "$KEEP_CONFIG" = 0 ]; then
      LOST="$LOST${LOST:+, }$id"
    fi
  done <<< "$(hex_settings custom)"
fi
[ -z "$LOST" ] || fail "Your own Hex config provides transformations that are turned on: $LOST.
Hex loads only one config file, so they would stop working, and Hex would then skip Open Mic too.
Nothing was changed. To go on:
  1. In Hex, turn them off in the Output pane and in every mode that uses them.
  2. Run $RETRY
     It saves your config as a backup in $DIR.
  3. To use them with Open Mic, copy them from the backup into the new hex.config.ts and turn them on again."

job_is_loaded() { launchctl print "$JOB" > /dev/null 2>&1; }

# Free means that nothing answers there and that the service could open it. Unlike
# lsof, this also sees the programs of other users.
port_is_free() {
  /usr/bin/python3 - "$1" 2> /dev/null <<'PY'
import socket, sys
address = ("127.0.0.1", int(sys.argv[1]))
with socket.socket() as s:
    s.settimeout(1)
    if s.connect_ex(address) == 0:
        sys.exit(1)
with socket.socket() as s:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(address)
PY
}
# A program that was just stopped can hold its port a little longer.
port_gets_free() {
  for _ in $(seq 1 10); do
    port_is_free "$1" && return 0
    sleep 0.5
  done
  return 1
}
PORT_TAKEN="Port $PORT is already in use. Stop that program and run $RETRY
or choose a free port: OPEN_MIC_PORT=NUMBER ${RETRY/OPEN_MIC_PORT=$PORT /}"

HAD_JOB=0
if [ "$SERVICE" = 1 ]; then
  job_is_loaded && HAD_JOB=1
  # A running Open Mic holds its own port, which is checked again once it has stopped.
  if [ "$HAD_JOB" = 0 ] || { [ -n "$OLD_PORT" ] && [ "$PORT" != "$OLD_PORT" ]; }; then
    port_is_free "$PORT" || fail "$PORT_TAKEN"
  fi
fi

say_step "Running the rules tests"
/usr/bin/python3 -m unittest discover -s "$HERE/tests" -p 'test_cleanup_rules.py' -q \
  || fail "The rules tests failed, so nothing was installed."

# ---------------------------------------------------------------- files

# Stop the job and wait until launchd has let go of it, which happens a little later.
stop_job() {
  launchctl bootout "$JOB" 2> /dev/null || true
  for _ in $(seq 1 20); do
    job_is_loaded || return 0
    sleep 0.5
  done
}

start_job() {
  for try in 1 2 3 4 5; do
    launchctl bootstrap "gui/$(id -u)" "$PLIST" 2> "$WORK/launchctl.txt" && return 0
    [ "$try" = 5 ] || sleep 1
  done
  return 1
}

# After a failure, put back the program files, job and plist that were there before.
JOB_TOUCHED=0
undo() {
  local result port="${OLD_PORT:-47821}"
  for f in $PROGRAM_FILES; do
    [ ! -f "$WORK/old/$f" ] || cp -p "$WORK/old/$f" "$DIR/$f"
  done
  [ "$JOB_TOUCHED" = 1 ] || return 0
  stop_job
  if [ -f "$WORK/old/job.plist" ]; then
    cp -p "$WORK/old/job.plist" "$PLIST"
    result="Your previous Open Mic was started again."
    port_gets_free "$port" || result="$result It cannot work until port $port is free."
    start_job || result="Your previous Open Mic could not be started again. Run $RETRY"
    echo "$result" >&2
  else
    rm -f "$PLIST"
    echo "The service was removed again. Your Hex config and settings were not changed." >&2
  fi
}

say_step "Copying files to $DIR"
mkdir -p "$DIR" "$WORK/old"
for f in $PROGRAM_FILES; do
  [ ! -f "$DIR/$f" ] || cp -p "$DIR/$f" "$WORK/old/$f"
done
[ ! -f "$PLIST" ] || cp -p "$PLIST" "$WORK/old/job.plist"
UNDO=1
for f in $PROGRAM_FILES; do
  cp "$HERE/src/$f" "$DIR/$f"
done
# known-words.txt belongs to the user once it exists.
[ -f "$DIR/known-words.txt" ] || cp "$HERE/src/known-words.txt" "$DIR/known-words.txt"
chmod 755 "$DIR/open-mic-server.py"

[ -s "$DIR/cleanup-token" ] || (umask 077; printf '%s\n' "$TOKEN" > "$DIR/cleanup-token")
chmod 600 "$DIR/cleanup-token"

# ---------------------------------------------------------------- service

# Post text to the service. Usage: ask <seconds> <text> [curl options]
ask() {
  local limit="$1" text="$2"; shift 2
  curl -q -s --noproxy '*' --max-time "$limit" -H "authorization: Bearer $TOKEN" "$@" \
    --data-binary "$text" "$SERVICE_URL" 2> /dev/null || true
}

if [ "$SERVICE" = 1 ]; then
  say_step "Starting the Open Mic service on port $PORT"
  JOB_TOUCHED=1
  stop_job
  port_gets_free "$PORT" || fail "$PORT_TAKEN"
  mkdir -p "$(dirname "$PLIST")" "$(dirname "$LOG")"
  render "$HERE/templates/launchd.plist" "$PLIST" xml \
    "LABEL=$LABEL" "DIR=$DIR" "PORT=$PORT" "CLAUDE=$CLAUDE" "CODEX=$CODEX" "HEX=$HEX" \
    "WORKER_PATH=$WORKER_PATH" "LOG=$LOG"
  chmod 644 "$PLIST"
  LOG_START=1  # where the log of this start begins
  [ ! -f "$LOG" ] || LOG_START=$(($(wc -c < "$LOG") + 1))
  start_job || fail "launchd would not start the service: $(cat "$WORK/launchctl.txt"). To try again, run $RETRY"
  # Only this exact reply proves that Open Mic, and not another program, is answering.
  READY=0
  GIVE_UP=$((SECONDS + 30))
  while [ "$SECONDS" -lt "$GIVE_UP" ]; do
    if [ "$(ask 2 'Open Mic is ready.')" = '<final>Open Mic is ready.</final>' ]; then
      READY=1; break
    fi
    sleep 0.5
  done
  [ "$READY" = 1 ] || fail "The Open Mic service did not answer. See $LOG
To try again, run $RETRY"
fi
UNDO=0  # from here on the new version works

# ---------------------------------------------------------------- Hex

say_step "Writing the Hex config"
NOW="$(date +%Y%m%d%H%M%S)"
# Hex refuses to load anything while both hex.config.js and hex.config.ts exist.
if exists "$DIR/hex.config.js"; then
  needs_approval
  mv "$DIR/hex.config.js" "$DIR/hex.config.js.before-open-mic.$NOW"
  echo "Your existing hex.config.js was saved as $DIR/hex.config.js.before-open-mic.$NOW"
fi
if [ "$KEEP_CONFIG" = 1 ]; then
  echo "Your additions to hex.config.ts were kept. If it no longer works, delete $CONFIG
and run $RETRY again, which writes Open Mic's own version."
elif ! cmp -s "$WORK/hex.config.ts" "$CONFIG"; then
  if exists "$CONFIG" && ! is_open_mics "$CONFIG" 2> /dev/null; then
    cp -pR "$CONFIG" "$CONFIG.before-open-mic.$NOW"  # -R keeps a link a link
    echo "Your existing hex.config.ts was saved as $CONFIG.before-open-mic.$NOW"
  elif exists "$CONFIG" && ! was_written_last "$CONFIG"; then
    # Another name than above: this one contains Open Mic, so uninstall must not restore it.
    (umask 077; cp "$CONFIG" "$CONFIG.edited.$NOW")
    if [ -f "$HASH_FILE" ]; then
      echo "Open Mic's hex.config.ts was edited. That version was saved as $CONFIG.edited.$NOW"
    else  # earlier versions stored no hash, so nobody knows whether it was edited
      echo "Your previous Open Mic config was saved as $CONFIG.edited.$NOW"
    fi
  fi
  needs_approval  # before the config, so that an interruption in between cannot lose it
  (umask 077; cp "$WORK/hex.config.ts" "$CONFIG.tmp")
  mv -f "$CONFIG.tmp" "$CONFIG"
fi
chmod 600 "$CONFIG"  # it contains the token
hash_of "$WORK/hex.config.ts" > "$HASH_FILE"

if [ "$SERVICE" = 0 ]; then
  echo; echo "Files installed for port $PORT. Service and Hex settings left unchanged (--no-service)."
  exit 0
fi

say_step "Turning on the Open Mic transformation in Hex"
NOT_TURNED_ON="Hex did not accept the change. The Open Mic service is running, but Hex does not use it yet.
Open Hex and run $RETRY
or turn on Open Mic cleanup in Hex's Output pane yourself."
read_hex || fail "$NOT_TURNED_ON"
MODE="$(hex_settings add)" || fail "$NOT_TURNED_ON"
if [ -n "$MODE" ]; then
  needs_approval
  "$HEX" settings set dictation_processing.default_mode "$MODE" > /dev/null || fail "$NOT_TURNED_ON"
fi

say_step "Checking that a model answers"
# Asked too early, a Claude that is still starting counts as failed, and the service then leaves
# it alone for a minute. So first wait until the log says that it is ready, or that it stopped.
claude_has_started() {
  case "$(tail -c "+$LOG_START" "$LOG")" in
    *"$(basename "$CLAUDE") is ready after"* | *"$(basename "$CLAUDE") did not start"*) return 0 ;;
  esac
  return 1
}
GIVE_UP=$((SECONDS + 30))
START_LIMIT=$((SECONDS + 15))
until claude_has_started || [ "$SECONDS" -ge "$START_LIMIT" ]; do sleep 0.5; done
# This sentence always needs a model. Claude may be slow once, so Codex counts only the third time.
ANSWERED=""
CODEX_ANSWERS=0
while [ "$ANSWERED" != Claude ] && [ "$CODEX_ANSWERS" -lt 3 ] && [ "$SECONDS" -lt "$GIVE_UP" ]; do
  rm -f "$WORK/headers.txt"
  ask 5 'It was like really slow.' -o /dev/null -D "$WORK/headers.txt"
  case "$(tr -d '\r' < "$WORK/headers.txt" 2> /dev/null | tr '[:upper:]' '[:lower:]')" in
    *"x-open-mic-source: claude"*) ANSWERED=Claude ;;
    *"x-open-mic-source: codex"*) ANSWERED=Codex; CODEX_ANSWERS=$((CODEX_ANSWERS + 1)) ;;
    *) sleep 1 ;;
  esac
done
# The full path, because an update keeps the installed claude, and another one may be on PATH.
CLAUDE_HELP="Run $(printf '%q' "$CLAUDE") in a terminal and sign in if it asks. If it works there, see $LOG"
OTHER="$(type -P claude || true)"
if [ -n "$OTHER" ] && ! [ "$OTHER" -ef "$CLAUDE" ]; then
  CLAUDE_HELP="$CLAUDE_HELP
Another claude is installed. To use it instead, run: OPEN_MIC_CLAUDE=$(printf '%q' "$(absolute "$OTHER")") $INSTALL"
fi
case "$ANSWERED" in
  Claude) echo "Claude answered." ;;
  Codex)
    warn "Claude did not answer, but Codex did. Until Claude works, Codex cleans up your dictations,
and those that need a model go to OpenAI.
$CLAUDE_HELP" ;;
  *)
    warn "No model answered. Dictations that need one get only the quick fixes until it does.
$CLAUDE_HELP" ;;
esac
if [ "$CODEX_FOUND" = 1 ]; then
  cat <<TEXT

Codex steps in while Claude cannot answer, and when no started Claude is ready, for example after
several dictations in quick succession. Those dictations go to OpenAI through your own Codex sign-in.
To use only Claude, run: OPEN_MIC_CODEX=off $INSTALL
TEXT
fi
if [ -n "$MISSING" ]; then
  warn "Hex has transformations turned on that no config provides: $MISSING
Hex skips Open Mic wherever they are selected. Turn them off in Hex."
fi
if [ "$(hex_settings rewriting)" = yes ]; then
  echo; echo "Note: Hex's own AI rewrite is also on. Turn it off in Hex if you want only Open Mic."
fi
UNDONE="$(hex_settings undone)"
if [ -n "$UNDONE" ]; then
  echo; echo "Note: Open Mic runs after these Hex steps and can undo them: $UNDONE. It should come first. \
To change that, turn Open Mic cleanup off in Hex's Output pane and run $INSTALL again."
fi
MODES="$(hex_settings without)"
if [ -n "$MODES" ]; then
  cat <<TEXT

These Hex modes have their own steps, so Open Mic does not run in them: $MODES
To add it to one, open Hex's Modes pane, pick the mode and turn on Open Mic cleanup.
TEXT
fi

cat <<TEXT

Open Mic is installed. It uses port $PORT.

Service log: $LOG
Remove:      $(printf '%q' "$HERE/uninstall.sh")

To test it, dictate these two sentences:
  "Um, can you check the the logs please?"  The local rules paste: Can you check the logs please?
  "It was like really slow."                ${ANSWERED:-A model} removes the "like".
TEXT
FINISHED=1  # on_exit adds the approval step, if there is one
