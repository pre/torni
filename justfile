app_dir := data_directory() / "daybook"
ext_dir := data_directory() / "gnome-shell/extensions"

# List the recipes.
default:
    @just --list

# Run the tests. /tmp is noexec, so the fake notify-send goes to ~/tmp.
test:
    TMPDIR="$HOME/tmp" /usr/bin/python3 -m unittest

# Install the script to ~/.local/bin, the systemd units, the daybook window and the top bar extension. Then start the timer.
install: && enable-timer
    install -D -m 0755 daybook_remind.py "$HOME/.local/bin/daybook-remind"
    install -D -m 0644 systemd/daybook-remind.service "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/daybook-remind.service"
    install -D -m 0644 systemd/daybook-remind.timer "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/daybook-remind.timer"
    systemctl --user daemon-reload
    install -D -m 0644 gnome/app/main.js "{{app_dir}}/main.js"
    install -D -m 0644 gnome/pet.repo.daybook.svg "{{data_directory()}}/icons/hicolor/scalable/apps/pet.repo.daybook.svg"
    # A new time of the theme directory makes GNOME read the icons again.
    touch "{{data_directory()}}/icons/hicolor"
    install -d "{{data_directory()}}/applications"
    sed 's|@APP_DIR@|{{app_dir}}|' gnome/pet.repo.daybook.desktop > "{{data_directory()}}/applications/pet.repo.daybook.desktop"
    gnome/ext-install.sh gnome/extension "{{ext_dir}}"

# Install as `install` does, then replace the running top bar button with no logout. An open window keeps its old code until it closes.
install-replace: install
    gnome/ext-replace.sh "{{ext_dir}}"

# Start the timer that shows the notifications.
enable-timer:
    systemctl --user enable --now daybook-remind.timer

# Open the daybook window from the source tree.
app:
    gjs -m gnome/app/main.js

# Load the extension in an isolated headless GNOME Shell with a fake daybook-remind.
ext-check:
    gnome/test/shell-check.sh gnome/extension

