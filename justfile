# List the recipes.
default:
    @just --list

# Run the tests. /tmp is noexec, so the fake notify-send goes to ~/tmp.
test:
    TMPDIR="$HOME/tmp" /usr/bin/python3 -m unittest
