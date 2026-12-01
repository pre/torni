# List the recipes.
default:
    @just --list

# Run the tests. /tmp is noexec, so the fake notify-send goes to ~/tmp.
test:
    TMPDIR="$HOME/tmp" /usr/bin/python3 -m unittest

# Install the script to ~/.local/bin and the systemd user units. The timer stays off.
install:
    install -D -m 0755 daybook_remind.py "$HOME/.local/bin/daybook-remind"
    install -D -m 0644 systemd/daybook-remind.service "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/daybook-remind.service"
    install -D -m 0644 systemd/daybook-remind.timer "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/daybook-remind.timer"
    systemctl --user daemon-reload
