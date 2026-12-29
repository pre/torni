// The torni window: the items of `torni list --json`, with clickable file
// paths, an item copy button, open, postpone, close and drag handles to
// reorder items. Each state change goes through torni, so that this window
// holds no logic of its own.
//
//   gjs -m main.js
import Adw from 'gi://Adw?version=1';
import Gdk from 'gi://Gdk?version=4.0';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Graphene from 'gi://Graphene?version=1.0';
import Gtk from 'gi://Gtk?version=4.0';
import Pango from 'gi://Pango';
import System from 'system';

Gio._promisify(Gio.Subprocess.prototype, 'communicate_utf8_async');

const HOME = GLib.get_home_dir();
const COMMAND = GLib.getenv('TORNI_BIN') || GLib.build_filenamev([HOME, '.local', 'bin', 'torni']);
const GROUPS = ['Overdue', 'Due', 'Next'];
const POSTPONE = [['Tomorrow', 1], ['In a week', 7]];
const DEFAULT_WIDTH = 760;
const CLAMP_MAX_WIDTH = 700;
const MAX_HEIGHT = 818;
const MIN_HEADER_HEIGHT = 47;
const COPIED_TIP_MS = 1500;

const app = new Adw.Application({application_id: 'pet.repo.torni'});
let window = null;
let toasts = null;
let groupsState = [];
let activeDrag = null;
let saving = Promise.resolve();
let loading = false;

async function run(args, stdin = null) {
    let flags = Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE;
    if (stdin !== null)
        flags |= Gio.SubprocessFlags.STDIN_PIPE;
    const proc = Gio.Subprocess.new([COMMAND, ...args], flags);
    const [stdout, stderr] = await proc.communicate_utf8_async(stdin, null);
    if (!proc.get_successful())
        throw new Error(stderr.trim() || `torni ${args[0]} failed`);
    return stdout;
}

const tilde = path => path.startsWith(`${HOME}/`) ? `~${path.slice(HOME.length)}` : path;
const inDays = days => GLib.DateTime.new_now_local().add_days(days).format('%Y-%m-%d');
const itemKey = item => ({path: item.path, date: item.date, time: item.time, text: item.text});
const itemText = item => `${item.text}\n${tilde(item.path)}`;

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

function showCopiedTip(widget) {
    widget._dismissTip?.();
    const popover = new Gtk.Popover({
        has_arrow: true,
        autohide: false,
        can_focus: false,
        position: Gtk.PositionType.TOP,
        css_classes: ['copied-tip'],
        child: new Gtk.Label({label: 'Copied to clipboard'}),
    });
    let timer = 0;
    let destroyId = 0;
    const dismiss = () => {
        if (timer) {
            GLib.source_remove(timer);
            timer = 0;
        }
        if (destroyId) {
            widget.disconnect(destroyId);
            destroyId = 0;
        }
        if (popover.get_parent()) {
            popover.popdown();
            popover.unparent();
        }
        if (widget._dismissTip === dismiss)
            widget._dismissTip = null;
    };
    widget._dismissTip = dismiss;
    destroyId = widget.connect('destroy', dismiss);
    popover.set_parent(widget);
    popover.popup();
    timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, COPIED_TIP_MS, () => {
        timer = 0;
        dismiss();
        return GLib.SOURCE_REMOVE;
    });
}

function copyText(text, anchor) {
    window.get_clipboard().set(text);
    showCopiedTip(anchor);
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

function loadCss() {
    const css = new Gtk.CssProvider();
    css.load_from_string(`
        .item-row { padding: 10px 12px; }
        .drag-handle { padding: 4px 2px; }
        .path-button {
            min-height: 0;
            min-width: 0;
            padding: 0;
            background: none;
            border: none;
            font-weight: normal;
        }
        .path-button:hover label { text-decoration: underline; }
        popover.copied-tip > contents { padding: 4px 8px; }
        row.dragging { opacity: 0.4; }
        row.drop-before { box-shadow: inset 0 2px 0 @accent_color; }
        row.drop-after { box-shadow: inset 0 -2px 0 @accent_color; }
    `);
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION);
}

function clearDropClasses(row) {
    row.remove_css_class('drop-before');
    row.remove_css_class('drop-after');
}

function clearAllDropIndicators() {
    for (const group of groupsState) {
        for (const entry of group.entries)
            clearDropClasses(entry.row);
    }
}

function saveOrder() {
    const payload = JSON.stringify(groupsState.flatMap(g => g.entries.map(e => itemKey(e.item))));
    saving = saving.then(() => run(['reorder'], payload)).catch(e => toast(e.message));
    return saving;
}

function makeDragHandle(row, item, group) {
    const handle = new Gtk.Box({
        valign: Gtk.Align.CENTER,
        css_classes: ['drag-handle'],
        cursor: Gdk.Cursor.new_from_name('grab', null),
    });
    handle.append(new Gtk.Image({icon_name: 'list-drag-handle-symbolic', css_classes: ['dim-label']}));
    labelled(handle, 'Drag to reorder');

    const dragSource = new Gtk.DragSource({actions: Gdk.DragAction.MOVE});
    dragSource.connect('prepare', (_source, x, y) => {
        const [ok, pt] = handle.compute_point(row, new Graphene.Point({x, y}));
        activeDrag = {
            group,
            row,
            hotX: ok ? Math.round(pt.x) : Math.round(x),
            hotY: ok ? Math.round(pt.y) : Math.round(y),
        };
        return Gdk.ContentProvider.new_for_value(JSON.stringify(itemKey(item)));
    });
    dragSource.connect('drag-begin', (source) => {
        source.set_icon(Gtk.WidgetPaintable.new(row), activeDrag?.hotX ?? 0, activeDrag?.hotY ?? 0);
        row.add_css_class('dragging');
    });
    dragSource.connect('drag-end', () => {
        row.remove_css_class('dragging');
        clearAllDropIndicators();
        activeDrag = null;
    });
    handle.add_controller(dragSource);

    const dropTarget = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE);
    const onMotion = (_target, _x, y) => {
        if (!activeDrag || activeDrag.group !== group)
            return 0;
        clearDropClasses(row);
        if (activeDrag.row === row)
            return Gdk.DragAction.MOVE;
        row.add_css_class(y < row.get_height() / 2 ? 'drop-before' : 'drop-after');
        return Gdk.DragAction.MOVE;
    };
    dropTarget.connect('enter', onMotion);
    dropTarget.connect('motion', onMotion);
    dropTarget.connect('leave', () => clearDropClasses(row));
    dropTarget.connect('drop', (_target, _value, _x, y) => {
        clearDropClasses(row);
        if (!activeDrag || activeDrag.group !== group)
            return false;
        const draggedRow = activeDrag.row;
        if (draggedRow === row)
            return true;
        const before = y < row.get_height() / 2;
        const fromIdx = group.entries.findIndex(e => e.row === draggedRow);
        if (fromIdx < 0)
            return false;
        const [entry] = group.entries.splice(fromIdx, 1);
        const targetIdx = group.entries.findIndex(e => e.row === row);
        const insertIdx = before ? targetIdx : targetIdx + 1;
        group.entries.splice(insertIdx, 0, entry);
        if (insertIdx === fromIdx)
            return true;
        GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            draggedRow.remove_css_class('dragging');
            if (draggedRow.get_parent() === group.listBox) {
                group.listBox.remove(draggedRow);
                group.listBox.insert(draggedRow, insertIdx);
            }
            return GLib.SOURCE_REMOVE;
        });
        saveOrder();
        return true;
    });
    row.add_controller(dropTarget);
    return handle;
}

function itemRow(item, group, dateGroup) {
    const row = new Gtk.ListBoxRow({activatable: false, selectable: false});
    const layout = new Gtk.Box({
        orientation: Gtk.Orientation.HORIZONTAL,
        spacing: 12,
        css_classes: ['item-row'],
    });
    row.child = layout;

    layout.append(makeDragHandle(row, item, group));

    const dateBox = new Gtk.Box({
        orientation: Gtk.Orientation.VERTICAL,
        valign: Gtk.Align.CENTER,
        spacing: 2,
    });
    dateBox.append(new Gtk.Label({
        label: item.date,
        xalign: 0,
        css_classes: ['numeric', 'dim-label'],
    }));
    dateBox.append(new Gtk.Label({
        label: item.time,
        xalign: 0,
        css_classes: ['caption', 'numeric', 'dim-label'],
    }));
    dateGroup.add_widget(dateBox);
    layout.append(dateBox);

    const body = new Gtk.Box({
        orientation: Gtk.Orientation.VERTICAL,
        hexpand: true,
        valign: Gtk.Align.CENTER,
        spacing: 3,
    });
    body.append(new Gtk.Label({
        label: item.text,
        xalign: 0,
        wrap: true,
        wrap_mode: Pango.WrapMode.WORD_CHAR,
    }));
    const pathButton = new Gtk.Button({
        halign: Gtk.Align.FILL,
        css_classes: ['flat', 'path-button'],
        cursor: Gdk.Cursor.new_from_name('pointer', null),
        child: new Gtk.Label({
            label: tilde(item.path),
            xalign: 0,
            wrap: true,
            wrap_mode: Pango.WrapMode.WORD_CHAR,
            css_classes: ['caption', 'dim-label'],
        }),
    });
    labelled(pathButton, 'Copy file path');
    pathButton.connect('clicked', () => copyText(tilde(item.path), pathButton));
    body.append(pathButton);
    layout.append(body);

    const actions = new Gtk.Box({spacing: 4, valign: Gtk.Align.CENTER});
    const copyBtn = iconButton('edit-copy-symbolic', 'Copy item',
        () => copyText(itemText(item), copyBtn));
    actions.append(copyBtn);
    actions.append(iconButton('external-link-symbolic', 'Open the memo', () => openFile(item.path)));

    // A Ziba card has no line: change it in the knowledge base.
    if (item.line !== null) {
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
        actions.append(labelled(new Gtk.MenuButton({
            icon_name: 'alarm-symbolic', popover, valign: Gtk.Align.CENTER, css_classes: ['flat'],
        }), 'Postpone'));
        actions.append(iconButton('object-select-symbolic', 'Done: change Remind: to Reminded:',
            () => change(['done', ...line], 'Done')));
    }
    layout.append(actions);
    return row;
}

function problemRow(problem) {
    const row = new Adw.ActionRow({
        title: problem.message,
        subtitle: tilde(problem.path) + (problem.line ? `:${problem.line}` : ''),
        use_markup: false,
    });
    row.add_suffix(iconButton('external-link-symbolic', 'Open the file', () => openFile(problem.path)));
    return row;
}

function section(title, rows) {
    const box = new Gtk.Box({orientation: Gtk.Orientation.VERTICAL, spacing: 12});
    box.append(new Gtk.Label({label: title, xalign: 0, css_classes: ['heading']}));
    const listBox = new Gtk.ListBox({css_classes: ['boxed-list'], selection_mode: Gtk.SelectionMode.NONE});
    for (const row of rows)
        listBox.append(row);
    box.append(listBox);
    return {box, listBox};
}

async function load() {
    if (loading || activeDrag)
        return;
    loading = true;
    try {
        await saving;
        let data;
        try {
            data = JSON.parse(await run(['list', '--json']));
        } catch (e) {
            groupsState = [];
            toasts.child = new Adw.StatusPage({
                icon_name: 'dialog-error-symbolic',
                title: 'Cannot read the reminders',
                description: GLib.markup_escape_text(e.message, -1),
            });
            return;
        }
        const empty = !data.items.length && !data.errors.length && !data.warnings.length;
        if (empty) {
            groupsState = [];
            toasts.child = new Adw.StatusPage({icon_name: 'object-select-symbolic', title: 'Nothing to remind'});
            return;
        }

        groupsState = [];
        const dateGroup = new Gtk.SizeGroup({mode: Gtk.SizeGroupMode.HORIZONTAL});
        const content = new Gtk.Box({
            orientation: Gtk.Orientation.VERTICAL,
            spacing: 24,
            margin_top: 24,
            margin_bottom: 24,
            margin_start: 12,
            margin_end: 12,
        });
        for (const name of GROUPS) {
            const items = data.items.filter(item => item.group === name);
            if (!items.length)
                continue;
            const group = {name, listBox: null, entries: []};
            const rows = items.map(item => {
                const row = itemRow(item, group, dateGroup);
                group.entries.push({item, row});
                return row;
            });
            const sec = section(name, rows);
            group.listBox = sec.listBox;
            groupsState.push(group);
            content.append(sec.box);
        }
        if (data.errors.length)
            content.append(section('Errors', data.errors.map(problemRow)).box);
        if (data.warnings.length)
            content.append(section('Warnings', data.warnings.map(problemRow)).box);

        const clamp = new Adw.Clamp({
            maximum_size: CLAMP_MAX_WIDTH,
            tightening_threshold: 480,
            child: content,
        });
        toasts.child = new Gtk.ScrolledWindow({
            hscrollbar_policy: Gtk.PolicyType.NEVER,
            vscrollbar_policy: Gtk.PolicyType.AUTOMATIC,
            propagate_natural_height: true,
            max_content_height: MAX_HEIGHT - MIN_HEADER_HEIGHT,
            child: clamp,
        });
    } finally {
        loading = false;
    }
}

app.connect('activate', async () => {
    if (!window) {
        loadCss();
        window = new Adw.ApplicationWindow({application: app, title: 'torni', default_width: DEFAULT_WIDTH});
        const header = new Adw.HeaderBar();
        header.pack_start(iconButton('view-refresh-symbolic', 'Read the memos again', () => load()));
        toasts = new Adw.ToastOverlay();
        const view = new Adw.ToolbarView({content: toasts});
        view.add_top_bar(header);
        window.content = view;
        // The memos change outside this window: read them again each time it comes to the front.
        window.connect('notify::is-active', () => {
            if (window.is_active && !activeDrag)
                load();
        });
    }
    await load();
    window.present();
});

System.exit(await app.runAsync([System.programInvocationName, ...ARGV]));
