#!/usr/bin/env bash
# Installs the top bar extension to DIR/daybook@repo.pet. It does not enable it.
#
#   ext-install.sh SOURCE DIR
#
# GNOME Shell imports a module one time in a session. Thus button.js goes to a
# directory code-<hash>, with a new name for each version, and the file
# code-dir has that name (see extension.js).
set -euo pipefail

if [[ $# -ne 2 || ! -f $1/extension.js ]]; then
  echo "usage: ext-install.sh SOURCE DIR" >&2
  exit 2
fi
source=$1
installed=$2/daybook@repo.pet

mkdir -p "$2"
new=$(mktemp -d "$2/.daybook-new.XXXXXX")
trap 'rm -rf "$new"' EXIT
chmod 0755 "$new"
cp -r "$source/extension.js" "$source/metadata.json" "$source/icons" "$new"
code=code-$(sha256sum "$source/button.js" | cut -c1-16)
mkdir "$new/$code"
cp "$source/button.js" "$new/$code"
echo "$code" > "$new/code-dir"
# ext-replace.sh compares the time of extension.js with the start of GNOME
# Shell. Thus a file that does not change keeps its time.
for file in extension.js metadata.json; do
  if cmp -s "$installed/$file" "$new/$file"; then
    touch -r "$installed/$file" "$new/$file"
  fi
done
rm -rf "$installed"
mv "$new" "$installed"
