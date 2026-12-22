#!/bin/bash
# Removes the Open Mic service, its Hex transformation and its files, and puts
# back the Hex config you had before installing. Your known-words.txt is kept.
#
#   ./uninstall.sh           remove Open Mic
#   ./uninstall.sh --help    show this text
#
# OPEN_MIC_DIR is the folder of the files (default: the one the service uses, else ~/.config/hex).
# Naming another folder than the service's removes only the files in it.
set -euo pipefail

for argument in "$@"; do
  case "$argument" in
    -h|--help) sed -n '2,/^# Naming/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) printf 'Error: Unknown argument: %s. Run ./uninstall.sh --help to see what it accepts.\n' "$argument" >&2; exit 1 ;;
  esac
done

LABEL="com.openmic.cleanup"
JOB="gui/$(id -u)/$LABEL"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/open-mic.log"
FOUND=0         # was anything of Open Mic here?
HEX_PROBLEM=""  # what the person has to do in Hex by hand

plist_value() {  # a setting of the installed service, or nothing
  [ ! -f "$PLIST" ] || /usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:$1" "$PLIST" 2> /dev/null || true
}
JOB_DIR="$(plist_value OPEN_MIC_DIR)"
JOB_DIR="${JOB_DIR:-$HOME/.config/hex}"
DIR="${OPEN_MIC_DIR:-$JOB_DIR}"
case "$DIR" in /*) ;; *) DIR="$PWD/$DIR" ;; esac
CONFIG="$DIR/hex.config.ts"

# OPEN_MIC_DIR can name a copy that neither the service nor Hex uses. Then only the copy's
# files are removed.
SERVICE=1
[ "$DIR" = "$JOB_DIR" ] || [ "$DIR" -ef "$JOB_DIR" ] || SERVICE=0

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# ---------------------------------------------------------------- Hex settings

HEX="$(type -P hex || true)"
[ -n "$HEX" ] || HEX="$(plist_value OPEN_MIC_HEX)"
[ -x "$HEX" ] || HEX=/Applications/Hex.app/Contents/MacOS/hex

# Print a setting without open-mic, or nothing if open-mic is not in it.
without_open_mic() {
  /usr/bin/python3 - "$1" 2> /dev/null <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    value = json.load(f)["settings"][0]["value"]
changed = False
for mode in value if isinstance(value, list) else [value]:
    steps = mode.get("transformations") or []
    if "open-mic" in steps:
        mode["transformations"] = [s for s in steps if s != "open-mic"]
        changed = True
if changed:
    print(json.dumps(value))
PY
}

if [ "$SERVICE" = 0 ]; then
  echo "The Open Mic service in $JOB_DIR and the Hex settings were left as they are."
elif [ -x "$HEX" ]; then
  # A mode for one app has its own list, so the default mode alone is not enough.
  for key in default_mode modes; do
    if "$HEX" settings get "dictation_processing.$key" --json > "$WORK/$key.json" 2> /dev/null \
       && NEW="$(without_open_mic "$WORK/$key.json")"; then
      [ -n "$NEW" ] || continue
      FOUND=1
      "$HEX" settings set "dictation_processing.$key" "$NEW" > /dev/null 2>&1 && continue
    fi
    HEX_PROBLEM="Hex did not answer or refused the change, so Open Mic may still be selected there.
While it is, Hex skips every transformation of that mode. Open Hex and run ./uninstall.sh again,
or turn off Open Mic cleanup yourself in the Output pane and in every mode that uses it."
  done
else
  echo "Hex was not found, so its settings were not changed."
fi

# ---------------------------------------------------------------- service

remove() {  # delete files, and note that Open Mic was here
  for file in "$@"; do
    if [ -e "$file" ]; then rm -f "$file"; FOUND=1; fi
  done
}

if [ "$SERVICE" = 1 ]; then
  if launchctl bootout "$JOB" 2> /dev/null; then FOUND=1; fi
  # launchd stops the job a little later. Until then it still uses the files and the log.
  for _ in $(seq 1 20); do
    launchctl print "$JOB" > /dev/null 2>&1 || break
    sleep 0.5
  done
  remove "$LOG"
  # Codex's own folder for Open Mic. auth.json in it is a link, so the sign-in itself stays.
  CACHE="$HOME/Library/Caches/open-mic"
  if [ -d "$CACHE" ]; then rm -rf "$CACHE"; FOUND=1; fi
fi

# ---------------------------------------------------------------- files

exists() { [ -e "$1" ] || [ -L "$1" ]; }  # a link counts even if its target is gone

restore_newest_backup() {
  local file newest="" stamp=""
  for file in "$DIR"/hex.config.js.before-open-mic.* "$DIR"/hex.config.ts.before-open-mic.*; do
    exists "$file" || continue
    if [[ -z "$newest" || ! "${file##*.}" < "$stamp" ]]; then newest="$file"; stamp="${file##*.}"; fi
  done
  [ -n "$newest" ] || return 0
  file="${newest%.before-open-mic.*}"
  mv "$newest" "$file"
  FOUND=1
  echo "Restored your earlier $(basename "$file"). Hex will ask you to approve it again."
}

if [ -f "$CONFIG" ] && grep -q 'Written by Open Mic' "$CONFIG"; then
  HASH="$(shasum -a 256 < "$CONFIG" | cut -d' ' -f1)"
  if [ "$HASH" != "$(cat "$DIR/.open-mic-config.sha256" 2> /dev/null || true)" ]; then
    # Never restored, because it contains Open Mic. Private, because it contains the token.
    (umask 077; cp "$CONFIG" "$CONFIG.edited.$(date +%Y%m%d%H%M%S)")
  fi
  remove "$CONFIG"
fi
# Also without an Open Mic config, because an interrupted install or uninstall can leave none.
# Hex loads nothing while both hex.config.js and hex.config.ts exist.
if ! exists "$CONFIG" && ! exists "$DIR/hex.config.js"; then restore_newest_backup; fi
remove "$DIR/cleanup_rules.py" "$DIR/cleanup-prompt.txt" "$DIR/open-mic-server.py" \
  "$DIR/base-words.txt" "$DIR/cleanup-token" "$DIR/.open-mic-config.sha256" \
  "$DIR/.open-mic-approve" "$CONFIG.tmp" \
  "$DIR"/__pycache__/cleanup_rules.*
rmdir "$DIR/__pycache__" 2> /dev/null || true
# Last, because it names the folder: after an interruption the next run still finds the files.
[ "$SERVICE" = 0 ] || remove "$PLIST" "$PLIST.tmp"

if [ "$FOUND" = 1 ]; then
  if [ "$SERVICE" = 1 ]; then echo "Open Mic removed."; else echo "Open Mic's files were removed from $DIR."; fi
  for file in "$DIR/known-words.txt" "$DIR"/hex.config.*.before-open-mic.* "$DIR"/hex.config.ts.edited.*; do
    if exists "$file"; then echo "Kept: $file"; fi
  done
else
  echo "Open Mic was not installed."
fi
if [ -n "$HEX_PROBLEM" ]; then
  printf '\nWarning: %s\n' "$HEX_PROBLEM" >&2
  exit 1
fi
