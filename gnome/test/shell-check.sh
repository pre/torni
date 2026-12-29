#!/usr/bin/env bash
# Loads the extension in an isolated headless GNOME Shell with a fake
# torni, and checks that the extension is ACTIVE and shows "1!"
# (one due item, one error). Then it checks ext-replace.sh: a new button.js
# runs with no logout, and a new extension.js asks for a logout. The shell has
# its own session bus, XDG directories and a keyfile GSettings backend below
# ~/tmp. It never uses the session, the settings or the extensions of the user.
#
#   shell-check.sh EXTENSION_DIR
set -euo pipefail

src=$(readlink -f "$1")
gnome=$(readlink -f "$(dirname "$0")/..")
uuid=torni@repo.pet
mkdir -p "$HOME/tmp"
sandbox=$(mktemp -d "$HOME/tmp/torni-shell-check.XXXXXX")

sandbox_pids() {
  local environ pid
  for environ in /proc/[0-9]*/environ; do
    pid=${environ#/proc/}
    pid=${pid%/environ}
    if { tr "\0" "\n" < "$environ"; } 2> /dev/null | grep -qxF "TORNI_CHECK_DIR=$sandbox"; then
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

extensions=$sandbox/data/gnome-shell/extensions
mkdir -p "$sandbox"/{home/.local/bin,data/gnome-shell/extensions,config/glib-2.0/settings,cache,state,run,tmp}
chmod 700 "$sandbox/run"
"$gnome/ext-install.sh" "$src" "$extensions"
# ext-replace.sh compares whole seconds: install before the login, as a person does.
sleep 1
/usr/bin/cat > "$sandbox/home/.local/bin/torni" << EOF
#!/bin/sh
echo "\$*" >> "$sandbox/calls"
echo '{"items": [{"group": "Next", "date": "2026-12-03", "overdue": false, "due": true, "source": "daybook", "state": null, "text": "a", "path": "/m.md", "line": 1, "raw": "Remind: 2026-12-03 a"}, {"group": "Next", "date": "2026-12-04", "overdue": false, "due": false, "source": "daybook", "state": null, "text": "b", "path": "/m.md", "line": 2, "raw": "Remind: 2026-12-04 b"}, {"group": "Waiting", "date": "2026-12-01", "overdue": true, "due": false, "source": "ziba", "state": "waiting", "text": "w", "path": "/w.md", "line": null, "raw": null}, {"group": "Backlog", "date": null, "overdue": false, "due": false, "source": "ziba", "state": "next", "text": "c", "path": "/c.md", "line": null, "raw": null}], "errors": [{"path": "/m.md", "line": 3, "message": "no text"}], "warnings": []}'
EOF
chmod +x "$sandbox/home/.local/bin/torni"
/usr/bin/cat > "$sandbox/config/glib-2.0/settings/keyfile" << EOF
[org/gnome/shell]
enabled-extensions=['$uuid']
disable-user-extensions=false
welcome-dialog-last-shown-version='999'
EOF

setsid env -i HOME="$sandbox/home" PATH=/usr/bin:/bin USER="$USER" LANG=C.UTF-8 TMPDIR="$sandbox/tmp" \
  XDG_DATA_HOME="$sandbox/data" XDG_CONFIG_HOME="$sandbox/config" XDG_CACHE_HOME="$sandbox/cache" \
  XDG_STATE_HOME="$sandbox/state" XDG_RUNTIME_DIR="$sandbox/run" XDG_CURRENT_DESKTOP=GNOME \
  GSETTINGS_BACKEND=keyfile GNOME_SHELL_SESSION_MODE=user NO_AT_BRIDGE=1 TORNI_CHECK_DIR="$sandbox" \
  /usr/bin/dbus-run-session -- /usr/bin/bash -c '
    echo "$DBUS_SESSION_BUS_ADDRESS" > "$1.new" && mv "$1.new" "$1"
    exec /usr/bin/gnome-shell --headless --wayland --no-x11 --sm-disable --mode=user --unsafe-mode \
      --virtual-monitor 1280x800 --wayland-display=torni-check' bash "$sandbox/bus" \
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

wait_for_eval() {
  local result=''
  for _ in $(seq 20); do
    result=$(eval_js "$1")
    [[ $result == *"$2"* ]] && break
    sleep 0.5
  done
  echo "$result"
}

label=$(wait_for_eval "Main.panel.statusArea['$uuid']._label.text" '"1!"')
echo "label: $label"
[[ $label == *'"1!"'* ]] || exit 1

replace() {
  "$gnome/ext-install.sh" "$sandbox/new" "$extensions"
  DBUS_SESSION_BUS_ADDRESS=$bus "$gnome/ext-replace.sh" "$extensions"
}

cp -r "$src" "$sandbox/new"
echo "TorniButton.prototype._version = 'new';" >> "$sandbox/new/button.js"
result=$(replace)
echo "new button.js: $result"
[[ $result == "The extension is replaced." ]] || exit 1
version=$(wait_for_eval "Main.panel.statusArea['$uuid']?._version ?? 'old'" '"new"')
label=$(wait_for_eval "Main.panel.statusArea['$uuid']._label.text" '"1!"')
echo "version: $version, label: $label"
[[ $version == *'"new"'* && $label == *'"1!"'* ]] || exit 1

echo "// new" >> "$sandbox/new/extension.js"
result=$(replace)
echo "new extension.js: $result"
[[ $result == *"Log out and log in"* ]] || exit 1

echo "calls: $(/usr/bin/cat "$sandbox/calls" 2> /dev/null | sort | uniq -c | xargs)"
if grep -i 'torni' "$sandbox/shell.log" | grep -iE 'error|warn'; then
  exit 1
fi
echo "OK"
