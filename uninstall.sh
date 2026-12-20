#!/bin/bash
# Removes the Open Mic service, its Hex transformation and its files, and puts
# back the hex.config.ts you had before installing. Your known-words.txt is kept.
set -euo pipefail

DIR="${OPEN_MIC_DIR:-$HOME/.config/hex}"
LABEL="com.openmic.cleanup"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"

HEX="$(command -v hex || true)"
[ -z "$HEX" ] && [ -x /Applications/Hex.app/Contents/MacOS/hex ] && HEX=/Applications/Hex.app/Contents/MacOS/hex
MODE_FILE="$(mktemp)"
trap 'rm -f "$MODE_FILE"' EXIT
if [ -n "$HEX" ] && "$HEX" settings get dictation_processing.default_mode --json > "$MODE_FILE" 2>/dev/null; then
  if MODE="$(/usr/bin/python3 - "$MODE_FILE" <<'PY'
import json, sys
value = json.load(open(sys.argv[1]))["settings"][0]["value"]
value["transformations"] = [t for t in value.get("transformations", []) if t != "open-mic"]
print(json.dumps(value))
PY
)"; then
    "$HEX" settings set dictation_processing.default_mode "$MODE" > /dev/null || true
  else
    echo "Could not update Hex's settings. Turn off the Open Mic transformation in Hex yourself."
  fi
fi

if [ -f "$DIR/hex.config.ts" ] && grep -q 'Written by Open Mic' "$DIR/hex.config.ts"; then
  rm -f "$DIR/hex.config.ts"
  # Put back the config you had before Open Mic, if there was one.
  LATEST="$(ls -1 "$DIR"/hex.config.ts.before-open-mic.* 2>/dev/null | sort | tail -1 || true)"
  if [ -n "$LATEST" ]; then
    mv "$LATEST" "$DIR/hex.config.ts"
    echo "Restored your earlier hex.config.ts. Hex will ask you to approve it again."
  fi
fi
rm -f "$DIR/cleanup_rules.py" "$DIR/cleanup-prompt.txt" "$DIR/open-mic-server.py" "$DIR/cleanup-token"
echo "Open Mic removed. Kept: $DIR/known-words.txt"
