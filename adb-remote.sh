#!/bin/bash
# adb-remote — TCP/IP ADB helper: connect/disconnect/status over Wi-Fi.
# Usage:
#   adb-remote.sh connect <ip:port>    adb connect to a TCP device
#   adb-remote.sh disconnect [ip:port] adb disconnect (default: all TCP devices)
#   adb-remote.sh devices              list all ADB devices (USB + TCP)
#   adb-remote.sh shell <cmd...>       run a command on the (first) device
#   adb-remote.sh status               device info summary
#   adb-remote.sh list-favorites       List saved favorite devices
#   adb-remote.sh add-favorite <ip:port>  Add a device to the favorites list
#   adb-remote.sh remove-favorite <ip:port> Remove a device from favorites
set -euo pipefail

SCRCPY_DIR="$HOME/tools/scrcpy"
export PATH="$SCRCPY_DIR:$PATH"
if [ -x "$HOME/android-sdk/platform-tools/adb" ]; then
  ADB="$HOME/android-sdk/platform-tools/adb"
elif [ -x "$SCRCPY_DIR/adb" ]; then
  ADB="$SCRCPY_DIR/adb"
fi
[ -x "$ADB" ] || { echo "ERROR: adb not found. Run install.sh first." >&2; exit 1; }

CFG_DIR="$HOME/.config/android-scrcpy-remote"
FAVORITES_FILE="$CFG_DIR/favorites.json"
ensure_favorites_file() {
  mkdir -p "$CFG_DIR"
  if [ ! -f "$FAVORITES_FILE" ]; then
    echo '[]' > "$FAVORITES_FILE"
  fi
}

get_favorites() {
  ensure_favorites_file
  python3 -c "
import json
with open('$FAVORITES_FILE') as f:
    data = json.load(f)
for entry in data:
    print(entry)
" 2>/dev/null || true
}

add_favorite() {
  ensure_favorites_file
  local target="$1"
  python3 -c "
import json
with open('$FAVORITES_FILE') as f:
    data = json.load(f)
if '$target' not in data:
    data.append('$target')
    with open('$FAVORITES_FILE', 'w') as f:
        json.dump(data, f, indent=2)
    print('Added: $target')
else:
    print('Already in favorites: $target')
"
}

remove_favorite() {
  ensure_favorites_file
  local target="$1"
  python3 -c "
import json
with open('$FAVORITES_FILE') as f:
    data = json.load(f)
before = len(data)
data = [x for x in data if x != '$target']
if len(data) < before:
    with open('$FAVORITES_FILE', 'w') as f:
        json.dump(data, f, indent=2)
    print('Removed: $target')
else:
    print('Not in favorites: $target')
"
}

cmd="${1:-help}"
shift || true

case "$cmd" in
  connect)
    [ $# -ge 1 ] || { echo "Usage: adb-remote.sh connect <ip:port>" >&2; exit 1; }
    "$ADB" connect "$@"
    ;;
  disconnect)
    if [ $# -ge 1 ]; then
      "$ADB" disconnect "$@"
    else
      # disconnect only TCP devices (serials containing ':')
      while read -r serial; do
        [ -n "$serial" ] && "$ADB" disconnect "$serial"
      done < <("$ADB" devices | awk '/device$/ && ($1 ~ /:/ || $1 ~ /_tcp/){print $1}')
    fi
    ;;
  devices)
    "$ADB" devices -l
    ;;
  shell)
    SERIAL=$("$ADB" devices | awk '/device$/{print $1; exit}')
    [ -n "$SERIAL" ] || { echo "No device." >&2; exit 1; }
    exec "$ADB" -s "$SERIAL" shell "$@"
    ;;
  status)
    "$ADB" devices
    while read -r serial; do
      [ -z "$serial" ] && continue
      echo "=== $serial ==="
      "$ADB" -s "$serial" shell getprop ro.product.model 2>/dev/null || true
      "$ADB" -s "$serial" shell getprop ro.build.version.release 2>/dev/null || true
      "$ADB" -s "$serial" shell dumpsys battery 2>/dev/null | grep -E 'level|status|health' || true
    done < <("$ADB" devices | awk '/device$/{print $1}')
    ;;
  list-favorites)
    echo "Favorite TCP devices:"
    while IFS= read -r line; do
      [ -z "$line" ] && continue
      echo "  $line"
    done < <(get_favorites)
    ;;
  add-favorite)
    [ $# -ge 1 ] || { echo "Usage: adb-remote.sh add-favorite <ip:port>" >&2; exit 1; }
    add_favorite "$@"
    ;;
  remove-favorite)
    [ $# -ge 1 ] || { echo "Usage: adb-remote.sh remove-favorite <ip:port>" >&2; exit 1; }
    remove_favorite "$@"
    ;;
  *)
    echo "Usage: adb-remote.sh {connect <ip:port>|disconnect [ip]|devices|shell <cmd>|status|list-favorites|add-favorite <ip:port>|remove-favorite <ip:port>}" >&2
    exit 1
    ;;
  esac
