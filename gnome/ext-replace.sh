#!/usr/bin/env bash
# Replaces the top bar button that runs in GNOME Shell with the version in
# DIR/daybook@repo.pet, with no logout. Run it after ext-install.sh. It uses
# the session bus of DBUS_SESSION_BUS_ADDRESS.
#
#   ext-replace.sh DIR
set -euo pipefail

uuid=daybook@repo.pet
installed=$1/$uuid
active=1
inactive=2

call() {
  /usr/bin/gdbus call --session "$@"
}

state() {
  call --dest org.gnome.Shell --object-path /org/gnome/Shell \
    --method org.gnome.Shell.Extensions.GetExtensionInfo "$uuid" |
    sed -n "s/.*'state': <\([0-9]*\).*/\1/p"
}

wait_for_state() {
  for _ in $(seq 100); do
    [[ $(state) == "$1" ]] && return
    sleep 0.1
  done
  echo "the state of the extension is '$(state)', not $1" >&2
  return 1
}

extension() {
  call --dest org.gnome.Shell --object-path /org/gnome/Shell \
    --method "org.gnome.Shell.Extensions.$1" "$uuid" > /dev/null
}

shell_start() {
  local pid
  pid=$(call --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
    --method org.freedesktop.DBus.GetConnectionUnixProcessID org.gnome.Shell |
    sed 's/.*uint32 \([0-9]*\).*/\1/')
  echo $(($(date +%s) - $(ps -o etimes= -p "$pid")))
}

if [[ $(state) != "$active" ]]; then
  echo "The extension is not active in GNOME Shell. The new files are installed."
  echo "If the extension is new, log out and log in."
  echo "Then run: gnome-extensions enable $uuid"
  exit 0
fi
if [[ $(stat -c %Y "$installed/extension.js") -ge $(shell_start) ]]; then
  echo "The new files are installed, but GNOME Shell started before this extension.js."
  echo "Log out and log in to use the new version."
  exit 0
fi

trap 'extension EnableExtension' EXIT
extension DisableExtension
wait_for_state "$inactive"
trap - EXIT
extension EnableExtension
wait_for_state "$active"
echo "The extension is replaced."
