#!/usr/bin/env bash
# Loads the extension in an isolated headless GNOME Shell with a fake
# daybook-remind, and checks that the extension is ACTIVE and shows "1!"
# (one due item, one error). The shell has its own session bus, XDG
# directories and a keyfile GSettings backend below ~/tmp. It never uses the
# session, the settings or the extensions of the user.
#
#   shell-check.sh EXTENSION_DIR
set -euo pipefail

src=$(readlink -f "$1")
uuid=daybook@repo.pet
mkdir -p "$HOME/tmp"
sandbox=$(mktemp -d "$HOME/tmp/daybook-shell-check.XXXXXX")

sandbox_pids() {
  local environ pid
  for environ in /proc/[0-9]*/environ; do
    pid=${environ#/proc/}
    pid=${pid%/environ}
    if { tr "\0" "\n" < "$environ"; } 2> /dev/null | grep -qxF "DAYBOOK_CHECK_DIR=$sandbox"; then
      echo "$pid"
    fi
  done
}

finish() {
  local status=$? pids signal
  for signal in TERM KILL; do
    pids=$(sandbox_pids)
    [[ -z $pids ]] && break
    kill -$signal $pids 2> /dev/null || true
    sleep 1
  done
  if [[ $status -eq 0 ]]; then rm -rf "$sandbox"; else echo "log: $sandbox/shell.log"; fi
  exit $status
}
trap finish EXIT

mkdir -p "$sandbox"/{home/.local/bin,data/gnome-shell/extensions,config/glib-2.0/settings,cache,state,run,tmp}
chmod 700 "$sandbox/run"
cp -r "$src" "$sandbox/data/gnome-shell/extensions/$uuid"
/usr/bin/cat > "$sandbox/home/.local/bin/daybook-remind" << EOF
#!/bin/sh
echo "\$*" >> "$sandbox/calls"
echo '{"items": [{"group": "Due", "date": "2026-12-03", "time": "09:00", "text": "a", "path": "/m.md", "line": 1, "raw": "Remind: 2026-12-03 a"}, {"group": "Next", "date": "2026-12-04", "time": "09:00", "text": "b", "path": "/m.md", "line": 2, "raw": "Remind: 2026-12-04 b"}], "errors": [{"path": "/m.md", "line": 3, "message": "no text"}], "warnings": []}'
EOF
chmod +x "$sandbox/home/.local/bin/daybook-remind"
/usr/bin/cat > "$sandbox/config/glib-2.0/settings/keyfile" << EOF
[org/gnome/shell]
enabled-extensions=['$uuid']
disable-user-extensions=false
welcome-dialog-last-shown-version='999'
EOF

setsid env -i HOME="$sandbox/home" PATH=/usr/bin:/bin USER="$USER" LANG=C.UTF-8 TMPDIR="$sandbox/tmp" \
  XDG_DATA_HOME="$sandbox/data" XDG_CONFIG_HOME="$sandbox/config" XDG_CACHE_HOME="$sandbox/cache" \
  XDG_STATE_HOME="$sandbox/state" XDG_RUNTIME_DIR="$sandbox/run" XDG_CURRENT_DESKTOP=GNOME \
  GSETTINGS_BACKEND=keyfile GNOME_SHELL_SESSION_MODE=user NO_AT_BRIDGE=1 DAYBOOK_CHECK_DIR="$sandbox" \
  /usr/bin/dbus-run-session -- /usr/bin/bash -c '
    echo "$DBUS_SESSION_BUS_ADDRESS" > "$1.new" && mv "$1.new" "$1"
    exec /usr/bin/gnome-shell --headless --wayland --no-x11 --sm-disable --mode=user --unsafe-mode \
      --virtual-monitor 1280x800 --wayland-display=daybook-check' bash "$sandbox/bus" \
  > "$sandbox/shell.log" 2>&1 < /dev/null &

for _ in $(seq 100); do [[ -s $sandbox/bus ]] && break; sleep 0.1; done
bus=$(/usr/bin/cat "$sandbox/bus")
if [[ -z $bus || $bus == "${DBUS_SESSION_BUS_ADDRESS:-}" || $bus == *"/run/user/"* ]]; then
  echo "FAIL: the sandbox bus '$bus' is empty or is the bus of the user" >&2
  exit 1
fi

eval_js() {
  /usr/bin/gdbus call --address "$bus" --dest org.gnome.Shell --object-path /org/gnome/Shell \
    --method org.gnome.Shell.Eval "$1" 2> /dev/null || true
}

state=''
for _ in $(seq 60); do
  state=$(eval_js "const e = Main.extensionManager.lookup('$uuid');
    !e ? 'none' : e.state === 1 ? 'ACTIVE' : e.state === 3 ? 'ERROR ' + e.error : 'state ' + e.state")
  [[ $state == *'"ACTIVE"'* || $state == *'"ERROR'* ]] && break
  sleep 0.5
done
echo "extension state: ${state:-no answer}"
[[ $state == *'"ACTIVE"'* ]] || exit 1

label=''
for _ in $(seq 20); do
  label=$(eval_js "Main.panel.statusArea['$uuid']._label.text")
  [[ $label == *'"1!"'* ]] && break
  sleep 0.5
done
echo "label: $label"
echo "calls: $(/usr/bin/cat "$sandbox/calls" 2> /dev/null | sort | uniq -c | xargs)"
if grep -i 'daybook' "$sandbox/shell.log" | grep -iE 'error|warn'; then
  exit 1
fi
[[ $label == *'"1!"'* ]]
echo "OK"
