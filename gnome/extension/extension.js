// A top bar button: the number of due reminders from `daybook-remind list --json`,
// and "!" when a memo has a wrong Remind: line. A click opens the daybook window.
// The extension only reads the JSON: daybook-remind holds the logic.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';

Gio._promisify(Gio.Subprocess.prototype, 'communicate_utf8_async');

const APP = 'pet.repo.daybook.desktop';
const COMMAND = GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'daybook-remind']);
const REFRESH_SECONDS = 60;

const DaybookButton = GObject.registerClass(
class DaybookButton extends PanelMenu.Button {
    _init(path) {
        super._init(0.0, 'daybook', true);
        this.accessible_name = 'daybook reminders';
        this._label = new St.Label({y_align: Clutter.ActorAlign.CENTER, style: 'padding-left: 4px;', visible: false});
        const box = new St.BoxLayout();
        box.add_child(new St.Icon({
            gicon: Gio.icon_new_for_string(`${path}/icons/daybook-symbolic.svg`),
            style_class: 'system-status-icon',
        }));
        box.add_child(this._label);
        this.add_child(box);
        this._cancellable = new Gio.Cancellable();
        this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, REFRESH_SECONDS, () => {
            this._refresh();
            return GLib.SOURCE_CONTINUE;
        });
        this._refresh();
    }

    vfunc_event(event) {
        const type = event.type();
        if (type !== Clutter.EventType.BUTTON_PRESS && type !== Clutter.EventType.TOUCH_BEGIN)
            return Clutter.EVENT_PROPAGATE;
        try {
            Gio.DesktopAppInfo.new(APP).launch([], global.create_app_launch_context(0, -1));
        } catch (e) {
            this._show('!', `Cannot open ${APP}: ${e.message}`);
        }
        return Clutter.EVENT_STOP;
    }

    async _refresh() {
        try {
            const proc = Gio.Subprocess.new([COMMAND, 'list', '--json'],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE);
            const [stdout, stderr] = await proc.communicate_utf8_async(null, this._cancellable);
            if (!proc.get_successful())
                throw new Error(stderr.trim());
            const data = JSON.parse(stdout);
            const due = data.items.filter(item => item.group !== 'Next').length;
            this._show(`${due || ''}${data.errors.length ? '!' : ''}`);
        } catch (e) {
            if (!e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                this._show('!', `daybook-remind list --json failed: ${e.message}`);
        }
    }

    _show(text, error = null) {
        this._label.text = text;
        this._label.visible = text !== '';
        if (error)
            console.warn(`daybook: ${error}`);
    }

    destroy() {
        this._cancellable.cancel();
        GLib.source_remove(this._timer);
        super.destroy();
    }
});

export default class DaybookExtension extends Extension {
    enable() {
        this._button = new DaybookButton(this.path);
        Main.panel.addToStatusArea(this.uuid, this._button);
    }

    disable() {
        this._button.destroy();
        this._button = null;
    }
}
