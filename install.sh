#!/bin/bash
# Open Mic installer for Hex on macOS.
#
#   ./install.sh                 install into ~/.config/hex and start the service
#   ./install.sh --no-service    install files only (no launchd job, no Hex settings change)
#
# Environment overrides: OPEN_MIC_DIR (default ~/.config/hex), OPEN_MIC_PORT (default 47821),
# OPEN_MIC_CLAUDE (path to the claude CLI).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="${OPEN_MIC_DIR:-$HOME/.config/hex}"
PORT="${OPEN_MIC_PORT:-47821}"
LABEL="com.openmic.cleanup"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/open-mic.log"
SERVICE=1
[ "${1:-}" = "--no-service" ] && SERVICE=0

say_step() { printf '\n==> %s\n' "$1"; }
fail() { printf 'Error: %s\n' "$1" >&2; exit 1; }

[ "$(uname)" = "Darwin" ] || fail "Open Mic runs on macOS only."
# /usr/bin/python3 exists on every Mac, but only works once the command line tools are installed.
xcode-select -p > /dev/null 2>&1 && /usr/bin/python3 -c 'pass' 2> /dev/null \
  || fail "Python is not set up. Install the Xcode command line tools first: xcode-select --install"
[[ "$PORT" =~ ^[0-9]+$ ]] || fail "OPEN_MIC_PORT must be a number."

CLAUDE="${OPEN_MIC_CLAUDE:-$(command -v claude || true)}"
[ -z "$CLAUDE" ] && [ -x "$HOME/.local/bin/claude" ] && CLAUDE="$HOME/.local/bin/claude"
[ -x "$CLAUDE" ] || fail "Claude Code (the claude command) was not found. Install it and sign in first: https://claude.com/claude-code"

HEX="$(command -v hex || true)"
[ -z "$HEX" ] && [ -x /Applications/Hex.app/Contents/MacOS/hex ] && HEX=/Applications/Hex.app/Contents/MacOS/hex
[ -n "$HEX" ] || fail "Hex was not found. Install it first: https://github.com/anomalyco/hex"

say_step "Running the rules tests"
/usr/bin/python3 -m unittest discover -s "$HERE/tests" -p 'test_cleanup_rules.py' -q

say_step "Copying files to $DIR"
mkdir -p "$DIR"
for f in cleanup_rules.py cleanup-prompt.txt open-mic-server.py; do
  cp "$HERE/src/$f" "$DIR/$f"
done
# Keep the user's own word list if they already have one.
[ -f "$DIR/known-words.txt" ] || cp "$HERE/src/known-words.txt" "$DIR/known-words.txt"
chmod 755 "$DIR/open-mic-server.py"

# The token only lets local apps call the service. It is generated here and never shipped.
if [ ! -s "$DIR/cleanup-token" ]; then
  (umask 077; /usr/bin/python3 -c 'import secrets; print(secrets.token_hex(16))' > "$DIR/cleanup-token")
fi
chmod 600 "$DIR/cleanup-token"

# Fill a template with values escaped for the file's language, so any path works.
# Usage: render <template> <output> <format: ts|xml> NAME=value...
render() {
  local template="$1" output="$2" format="$3"; shift 3
  /usr/bin/python3 - "$template" "$output" "$format" "$@" <<'PY'
import json, os, sys
from xml.sax.saxutils import escape
template, output, fmt, pairs = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
text = open(template).read()
for pair in pairs:
    name, value = pair.split("=", 1)
    text = text.replace(f"__{name}__", json.dumps(value) if fmt == "ts" else escape(value))
import re
if re.search(r"__(SERVICE|TOKEN|CLAUDE|PROMPT_FILE|LABEL|DIR|PORT|LOG)__", text):
    sys.exit(f"unfilled placeholder in {template}")
tmp = output + ".tmp"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.write(text)
os.chmod(tmp, 0o600)
os.replace(tmp, output)  # the old file, and its permissions, are replaced as a whole
PY
}

say_step "Writing the Hex config"
if [ -f "$DIR/hex.config.ts" ] && ! grep -q 'Written by Open Mic' "$DIR/hex.config.ts"; then
  BACKUP="$DIR/hex.config.ts.before-open-mic.$(date +%Y%m%d%H%M%S)"
  cp -p "$DIR/hex.config.ts" "$BACKUP"
  echo "Your existing hex.config.ts was saved as $BACKUP"
fi
render "$HERE/templates/hex.config.ts" "$DIR/hex.config.ts" ts \
  "SERVICE=http://127.0.0.1:$PORT/clean" "TOKEN=$(cat "$DIR/cleanup-token")" \
  "CLAUDE=$CLAUDE" "PROMPT_FILE=$DIR/cleanup-prompt.txt"

if [ "$SERVICE" = 0 ]; then
  echo; echo "Files installed. Service and Hex settings left unchanged (--no-service)."
  exit 0
fi

say_step "Starting the Open Mic service"
if ! launchctl print "gui/$(id -u)/$LABEL" > /dev/null 2>&1 \
   && lsof -nP -iTCP:"$PORT" -sTCP:LISTEN > /dev/null 2>&1; then
  fail "Port $PORT is already in use. Stop that program, or run again with OPEN_MIC_PORT set to a free port."
fi
mkdir -p "$HOME/Library/LaunchAgents"
render "$HERE/templates/launchd.plist" "$PLIST" xml \
  "LABEL=$LABEL" "DIR=$DIR" "PORT=$PORT" "CLAUDE=$CLAUDE" "LOG=$LOG"
chmod 644 "$PLIST"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
READY=0
for _ in $(seq 1 40); do
  if curl -sf -o /dev/null -H "authorization: Bearer $(cat "$DIR/cleanup-token")" \
       --data-binary "Open Mic is ready." "http://127.0.0.1:$PORT/clean"; then
    READY=1; break
  fi
  sleep 0.5
done
[ "$READY" = 1 ] || fail "The Open Mic service did not answer. See $LOG"

say_step "Turning on the Open Mic transformation in Hex"
MODE_FILE="$(mktemp)"
trap 'rm -f "$MODE_FILE"' EXIT
"$HEX" settings get dictation_processing.default_mode --json > "$MODE_FILE"
MODE="$(/usr/bin/python3 - "$MODE_FILE" <<'PY'
import json, sys
try:
    value = json.load(open(sys.argv[1]))["settings"][0]["value"]
    transformations = value.setdefault("transformations", [])
except (KeyError, IndexError, TypeError, ValueError):
    sys.exit("Could not read Hex's dictation settings.")
if "open-mic" not in transformations:
    transformations.append("open-mic")
print(json.dumps(value))
if value.get("post_processing", {}).get("enabled"):
    print("Note: Hex's own AI rewrite (post-processing) is also on. "
          "Turn it off in Hex if you want only Open Mic.", file=sys.stderr)
PY
)" || fail "Could not read Hex's dictation settings. Turn on the Open Mic transformation in Hex yourself."
"$HEX" settings set dictation_processing.default_mode "$MODE" > /dev/null

cat <<EOF

Open Mic is installed.

One step left: open Hex, go to the Output pane and approve the Open Mic config.
Hex asks once, because the config calls the local service and the claude command.

Service log: $LOG
Remove:      $HERE/uninstall.sh
EOF
