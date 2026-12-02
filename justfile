app_dir := data_directory() / "torni"
ext_dir := data_directory() / "gnome-shell/extensions"

# List the recipes.
default:
    @just --list

# Run the tests. /tmp is noexec, so the fake notify-send goes to ~/tmp.
test:
    TMPDIR="$HOME/tmp" /usr/bin/python3 -m unittest

# Install the script to ~/.local/bin, the systemd units, the torni window and the top bar extension. Then start the timer.
install: && enable-timer
    install -D -m 0755 torni.py "$HOME/.local/bin/torni"
    install -D -m 0644 systemd/torni.service "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/torni.service"
    install -D -m 0644 systemd/torni.timer "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/torni.timer"
    systemctl --user daemon-reload
    install -D -m 0644 gnome/app/main.js "{{app_dir}}/main.js"
    install -D -m 0644 gnome/pet.repo.torni.svg "{{data_directory()}}/icons/hicolor/scalable/apps/pet.repo.torni.svg"
    # A new time of the theme directory makes GNOME read the icons again.
    touch "{{data_directory()}}/icons/hicolor"
    install -d "{{data_directory()}}/applications"
    sed 's|@APP_DIR@|{{app_dir}}|' gnome/pet.repo.torni.desktop > "{{data_directory()}}/applications/pet.repo.torni.desktop"
    gnome/ext-install.sh gnome/extension "{{ext_dir}}"

# Install as `install` does, then replace the running top bar button with no logout. An open window keeps its old code until it closes.
install-replace: install
    gnome/ext-replace.sh "{{ext_dir}}"

# Start the timer that shows the notifications.
enable-timer:
    systemctl --user enable --now torni.timer

# Open the torni window from the source tree.
app:
    gjs -m gnome/app/main.js

# Load the extension in an isolated headless GNOME Shell with a fake torni.
ext-check:
    gnome/test/shell-check.sh gnome/extension

