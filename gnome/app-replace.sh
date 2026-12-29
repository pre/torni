#!/usr/bin/env bash
# Replaces the running torni window process with the version in DIR/main.js.
# Run it after `install`. It uses the session bus of DBUS_SESSION_BUS_ADDRESS.
#
#   app-replace.sh DIR
set -euo pipefail

app=pet.repo.torni
script=$1/main.js
[[ -f $script ]] || { echo "no window script at $script" >&2; exit 2; }

call() {
  /usr/bin/gdbus call --session --dest org.freedesktop.DBus \
    --object-path /org/freedesktop/DBus "$@"
}

runs() {
  [[ $(call --method org.freedesktop.DBus.NameHasOwner "$app") == "(true,)" ]]
}

owner_pid() {
  call --method org.freedesktop.DBus.GetConnectionUnixProcessID "$app" |
    sed 's/.*uint32 \([0-9]*\).*/\1/'
}

wait_for() {
  local state
  for _ in $(seq 50); do
    state=no
    runs && state=yes
    [[ $state == "$1" ]] && return 0
    sleep 0.1
  done
  return 1
}

if ! runs; then
  echo "No torni window is running. The new files are installed."
  exit 0
fi

pid=$(owner_pid)
kill -TERM "$pid"
wait_for no || { echo "torni (pid $pid) did not stop in 5 s" >&2; exit 1; }

/usr/bin/setsid -f /usr/bin/systemd-cat -t "$app.desktop" /usr/bin/gjs -m "$script" </dev/null >/dev/null 2>&1
wait_for yes || {
  echo "torni did not start. See: journalctl --user -t $app.desktop" >&2
  exit 1
}
echo "The torni window is replaced."
