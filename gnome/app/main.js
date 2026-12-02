// The daybook window: the items of `daybook-remind list --json`, with buttons
// that open a memo, postpone a line or close it. Each change goes through
// daybook-remind, so that this window holds no logic of its own.
//
//   gjs -m main.js
import Adw from 'gi://Adw?version=1';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Gtk from 'gi://Gtk?version=4.0';
import System from 'system';

Gio._promisify(Gio.Subprocess.prototype, 'communicate_utf8_async');

const HOME = GLib.get_home_dir();
const COMMAND = GLib.build_filenamev([HOME, '.local', 'bin', 'daybook-remind']);
const GROUPS = ['Overdue', 'Due', 'Next'];
const POSTPONE = [['Tomorrow', 1], ['In a week', 7]];

const app = new Adw.Application({application_id: 'pet.repo.daybook'});
let window = null;
let toasts = null;

async function run(args) {
    const proc = Gio.Subprocess.new([COMMAND, ...args],
        Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE);
    const [stdout, stderr] = await proc.communicate_utf8_async(null, null);
    if (!proc.get_successful())
        throw new Error(stderr.trim() || `daybook-remind ${args[0]} failed`);
    return stdout;
}

const tilde = path => path.startsWith(`${HOME}/`) ? `~${path.slice(HOME.length)}` : path;
const inDays = days => GLib.DateTime.new_now_local().add_days(days).format('%Y-%m-%d');

function toast(text) {
    toasts.add_toast(new Adw.Toast({title: GLib.markup_escape_text(text, -1), timeout: 5}));
}

function labelled(widget, label) {
    widget.tooltip_text = label;
    widget.update_property([Gtk.AccessibleProperty.LABEL], [label]);
    return widget;
}

function iconButton(icon, label, onClick) {
    const button = new Gtk.Button({icon_name: icon, valign: Gtk.Align.CENTER, css_classes: ['flat']});
    button.connect('clicked', onClick);
    return labelled(button, label);
}

function openFile(path) {
    new Gtk.FileLauncher({file: Gio.File.new_for_path(path)}).launch(window, null, (launcher, result) => {
        try {
            launcher.launch_finish(result);
        } catch (e) {
            toast(e.message);
        }
    });
}

async function change(args, message) {
    try {
        await run(args);
        toast(message);
    } catch (e) {
        toast(e.message);
    }
    await load();
}

function itemRow(item) {
    const row = new Adw.ActionRow({
        title: item.text,
        subtitle: `${item.date} ${item.time}   ${tilde(item.path)}`,
        use_markup: false,
    });
    row.add_suffix(iconButton('document-open-symbolic', 'Open the memo', () => openFile(item.path)));
    // A Ziba card has no line: change it in the knowledge base.
    if (item.line === null)
        return row;

    const line = [item.path, String(item.line), item.raw];
    const choices = new Gtk.Box({orientation: Gtk.Orientation.VERTICAL});
    const popover = new Gtk.Popover({child: choices});
    for (const [label, days] of POSTPONE) {
        const button = new Gtk.Button({label, css_classes: ['flat']});
        button.connect('clicked', () => {
            popover.popdown();
            change(['postpone', ...line, inDays(days)], `Postponed to ${inDays(days)}`);
        });
        choices.append(button);
    }
    row.add_suffix(labelled(new Gtk.MenuButton({
        icon_name: 'alarm-symbolic', popover, valign: Gtk.Align.CENTER, css_classes: ['flat'],
    }), 'Postpone'));
    row.add_suffix(iconButton('object-select-symbolic', 'Done: change Remind: to Reminded:',
        () => change(['done', ...line], 'Done')));
    return row;
}

function problemRow(problem) {
    const row = new Adw.ActionRow({
        title: problem.message,
        subtitle: tilde(problem.path) + (problem.line ? `:${problem.line}` : ''),
        use_markup: false,
    });
    row.add_suffix(iconButton('document-open-symbolic', 'Open the file', () => openFile(problem.path)));
    return row;
}

function group(title, rows) {
    const result = new Adw.PreferencesGroup({title});
    rows.forEach(row => result.add(row));
    return result;
}

async function load() {
    let data;
    try {
        data = JSON.parse(await run(['list', '--json']));
    } catch (e) {
        toasts.child = new Adw.StatusPage({
            icon_name: 'dialog-error-symbolic',
            title: 'Cannot read the reminders',
            description: GLib.markup_escape_text(e.message, -1),
        });
        return;
    }
    const page = new Adw.PreferencesPage();
    for (const name of GROUPS) {
        const items = data.items.filter(item => item.group === name);
        if (items.length)
            page.add(group(name, items.map(itemRow)));
    }
    if (data.errors.length)
        page.add(group('Errors', data.errors.map(problemRow)));
    if (data.warnings.length)
        page.add(group('Warnings', data.warnings.map(problemRow)));
    const empty = !data.items.length && !data.errors.length && !data.warnings.length;
    toasts.child = empty ? new Adw.StatusPage({icon_name: 'object-select-symbolic', title: 'Nothing to remind'}) : page;
}

app.connect('activate', () => {
    if (!window) {
        window = new Adw.ApplicationWindow({application: app, title: 'daybook', default_width: 760, default_height: 620});
        const header = new Adw.HeaderBar();
        header.pack_start(iconButton('view-refresh-symbolic', 'Read the memos again', () => load()));
        toasts = new Adw.ToastOverlay();
        const view = new Adw.ToolbarView({content: toasts});
        view.add_top_bar(header);
        window.content = view;
        // The memos change outside this window: read them again each time it comes to the front.
        window.connect('notify::is-active', () => {
            if (window.is_active)
                load();
        });
    }
    window.present();
    load();
});

System.exit(await app.runAsync([System.programInvocationName, ...ARGV]));
