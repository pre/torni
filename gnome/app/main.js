// The torni window: the items of `torni list --json`, grouped into Now, Next,
// Waiting and Backlog, with clickable date pickers, clickable file paths, item
// copy, open, done, drop and drag handles to reorder or move items between
// groups. Each state change goes through torni.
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
const GROUPS = ['Now', 'Next', 'Waiting', 'Backlog'];
const QUICK_DATES = [['Today', 0], ['Tomorrow', 1], ['+1 week', 7]];
const DEFAULT_WIDTH = 760;
const CLAMP_MAX_WIDTH = 700;
const MAX_HEIGHT = 818;
const MIN_HEADER_HEIGHT = 47;
const COPIED_TIP_MS = 1500;
const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;

const app = new Adw.Application({application_id: 'pet.repo.torni'});
let window = null;
let toasts = null;
let scrolled = null;
let clamp = null;
let groupsState = [];
let activeDrag = null;
let activePopover = null;
let saving = Promise.resolve();
let loading = false;
let reloadQueued = false;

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
const itemText = item => `${item.text}\n${tilde(item.path)}`;
const homeGroup = item => item.date ? 'Next' : 'Backlog';
const canDropInto = (item, targetGroupName) =>
    targetGroupName === 'Now'
    || targetGroupName === 'Waiting'
    || targetGroupName === homeGroup(item);

function parseIsoDate(text) {
    const match = ISO_DATE.exec(text.trim());
    if (!match)
        return null;
    const year = Number(match[1]);
    const month = Number(match[2]);
    const day = Number(match[3]);
    const dt = GLib.DateTime.new_local(year, month, day, 0, 0, 0);
    if (!dt || dt.get_year() !== year || dt.get_month() !== month || dt.get_day_of_month() !== day)
        return null;
    return dt;
}

function toast(text) {
    toasts.add_toast(new Adw.Toast({title: GLib.markup_escape_text(text, -1), timeout: 5}));
}

function clearFocusInside(widget) {
    const focused = window?.get_focus();
    if (focused && (focused === widget || focused.is_ancestor(widget)))
        window.set_focus(null);
}

function showStatusPage(page) {
    clearFocusInside(clamp);
    clamp.child = null;
    scrolled.vadjustment.value = 0;
    toasts.child = page;
}

function labelled(widget, label) {
    widget.tooltip_text = label;
    widget.update_property([Gtk.AccessibleProperty.LABEL], [label]);
    return widget;
}

function iconButton(icon, label, onClick) {
    const button = new Gtk.Button({
        icon_name: icon,
        valign: Gtk.Align.CENTER,
        focus_on_click: false,
        css_classes: ['flat'],
    });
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

function applyDate(item, dateStr) {
    if (item.line !== null) {
        change(['postpone', item.path, String(item.line), item.raw, dateStr], `Date set to ${dateStr}`);
    } else if (dateStr) {
        change(['set-due', item.path, dateStr], `Due date set to ${dateStr}`);
    } else {
        change(['set-due', item.path], 'Due date cleared');
    }
}

function openDatePicker(anchor, item) {
    if (activePopover) {
        activePopover.popdown();
        activePopover = null;
    }

    const box = new Gtk.Box({
        orientation: Gtk.Orientation.VERTICAL,
        spacing: 8,
        margin_top: 8,
        margin_bottom: 8,
        margin_start: 8,
        margin_end: 8,
    });

    const entryRow = new Gtk.Box({orientation: Gtk.Orientation.HORIZONTAL, spacing: 6});
    const entry = new Gtk.Entry({
        text: item.date || inDays(0),
        placeholder_text: 'YYYY-MM-DD',
        width_chars: 11,
        hexpand: true,
        css_classes: ['numeric'],
    });
    const setBtn = new Gtk.Button({label: 'Set', css_classes: ['suggested-action']});
    entryRow.append(entry);
    entryRow.append(setBtn);
    box.append(entryRow);

    const quickRow = new Gtk.Box({orientation: Gtk.Orientation.HORIZONTAL, spacing: 4});
    box.append(quickRow);

    const calendar = new Gtk.Calendar();
    const initial = parseIsoDate(item.date || '') || GLib.DateTime.new_now_local();
    calendar.select_day(initial);
    box.append(calendar);

    const popover = new Gtk.Popover({
        has_arrow: true,
        autohide: true,
        position: Gtk.PositionType.BOTTOM,
        child: box,
    });
    activePopover = popover;

    let destroyId = 0;
    const cleanup = () => {
        if (destroyId) {
            anchor.disconnect(destroyId);
            destroyId = 0;
        }
        if (popover.get_parent())
            popover.unparent();
        if (activePopover === popover)
            activePopover = null;
    };
    const close = () => {
        if (popover.get_parent())
            popover.popdown();
        cleanup();
    };

    const submitText = () => {
        const text = entry.get_text().trim();
        if (!text && item.line === null) {
            close();
            applyDate(item, '');
            return;
        }
        const dt = parseIsoDate(text);
        if (!dt) {
            entry.add_css_class('error');
            return;
        }
        const formatted = dt.format('%Y-%m-%d');
        close();
        applyDate(item, formatted);
    };

    for (const [label, days] of QUICK_DATES) {
        const btn = new Gtk.Button({label, css_classes: ['flat'], hexpand: true});
        btn.connect('clicked', () => {
            const target = inDays(days);
            close();
            applyDate(item, target);
        });
        quickRow.append(btn);
    }
    if (item.line === null && item.date) {
        const clearBtn = new Gtk.Button({label: 'Clear', css_classes: ['flat']});
        clearBtn.connect('clicked', () => {
            close();
            applyDate(item, '');
        });
        quickRow.append(clearBtn);
    }

    let syncing = false;
    let navigating = false;
    const markNavigating = () => {
        navigating = true;
        GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            navigating = false;
            return GLib.SOURCE_REMOVE;
        });
    };
    for (const sig of ['prev-month', 'next-month', 'prev-year', 'next-year'])
        calendar.connect(sig, markNavigating);

    calendar.connect('day-selected', () => {
        if (syncing || navigating)
            return;
        const picked = calendar.get_date().format('%Y-%m-%d');
        close();
        applyDate(item, picked);
    });

    entry.connect('changed', () => {
        entry.remove_css_class('error');
        const dt = parseIsoDate(entry.get_text());
        if (!dt)
            return;
        syncing = true;
        calendar.select_day(dt);
        syncing = false;
    });
    entry.connect('activate', submitText);
    setBtn.connect('clicked', submitText);

    destroyId = anchor.connect('destroy', close);
    popover.connect('closed', () => {
        GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            cleanup();
            return GLib.SOURCE_REMOVE;
        });
    });

    popover.set_parent(anchor);
    popover.popup();
    entry.grab_focus();
    entry.select_region(0, -1);
}

function loadCss() {
    const css = new Gtk.CssProvider();
    css.load_from_string(`
        .item-row { padding: 10px 12px; }
        .drag-handle { padding: 4px 2px; }
        .date-button {
            min-height: 0;
            min-width: 0;
            padding: 2px 6px;
            font-weight: normal;
        }
        .overdue-date {
            color: @warning_color;
            font-weight: 600;
        }
        .path-button {
            min-height: 0;
            min-width: 0;
            padding: 0;
            background: none;
            border: none;
            font-weight: normal;
        }
        .path-button:hover label { text-decoration: underline; }
        .empty-drop-row { padding: 14px 12px; }
        popover.copied-tip > contents { padding: 4px 8px; }
        row.dragging { opacity: 0.4; }
        row.drop-before { box-shadow: inset 0 2px 0 @accent_color; }
        row.drop-after { box-shadow: inset 0 -2px 0 @accent_color; }
        row.drop-into { box-shadow: inset 0 0 0 2px @accent_color; }
    `);
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION);
}

function clearDropClasses(row) {
    row.remove_css_class('drop-before');
    row.remove_css_class('drop-after');
    row.remove_css_class('drop-into');
}

function clearAllDropIndicators() {
    for (const group of groupsState) {
        if (group.emptyRow)
            clearDropClasses(group.emptyRow);
        for (const entry of group.entries)
            clearDropClasses(entry.row);
    }
}

function saveOrder(stateChange = null) {
    const payload = JSON.stringify(
        groupsState.flatMap(g => g.entries.map(e => ({
            path: e.item.path,
            text: e.item.text,
            group: g.name,
        }))),
    );
    let failedStateChange = false;
    saving = saving.then(async () => {
        if (stateChange) {
            await run(['set-state', stateChange.path, stateChange.state]);
            toast(`Status set to ${stateChange.state}`);
        }
        await run(['reorder'], payload);
    }).catch(e => {
        toast(e.message);
        if (stateChange)
            failedStateChange = true;
    });
    if (stateChange) {
        saving.then(() => {
            if (failedStateChange)
                load();
        });
    }
    return saving;
}

function syncEmptyRow(group) {
    if (!group.emptyRow)
        return;
    const isEmpty = group.entries.length === 0;
    const attached = group.emptyRow.get_parent() === group.listBox;
    if (isEmpty && !attached)
        group.listBox.append(group.emptyRow);
    else if (!isEmpty && attached)
        group.listBox.remove(group.emptyRow);
}

function moveEntry(entry, toGroup, insertIdx) {
    const fromGroup = entry.group;
    const fromIdx = fromGroup.entries.indexOf(entry);
    if (fromIdx < 0)
        return false;
    fromGroup.entries.splice(fromIdx, 1);
    const clampedIdx = Math.max(0, Math.min(insertIdx, toGroup.entries.length));
    toGroup.entries.splice(clampedIdx, 0, entry);
    entry.group = toGroup;
    if (fromGroup === toGroup && clampedIdx === fromIdx)
        return true;

    let stateChange = null;
    if (entry.item.line === null && (fromGroup.name === 'Waiting') !== (toGroup.name === 'Waiting')) {
        const newState = toGroup.name === 'Waiting' ? 'waiting' : 'next';
        entry.item.state = newState;
        if (!entry.item.date && entry.dateLabel)
            entry.dateLabel.label = newState;
        stateChange = {path: entry.item.path, state: newState};
    }

    const draggedRow = entry.row;
    GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
        draggedRow.remove_css_class('dragging');
        clearFocusInside(draggedRow);
        if (draggedRow.get_parent() === fromGroup.listBox)
            fromGroup.listBox.remove(draggedRow);
        syncEmptyRow(fromGroup);
        syncEmptyRow(toGroup);
        toGroup.listBox.insert(draggedRow, clampedIdx);
        return GLib.SOURCE_REMOVE;
    });
    saveOrder(stateChange);
    return true;
}

function makeEmptyDropRow(group, text) {
    const row = new Gtk.ListBoxRow({activatable: false, selectable: false});
    row.child = new Gtk.Label({
        label: text,
        xalign: 0,
        css_classes: ['caption', 'dim-label', 'empty-drop-row'],
    });
    const dropTarget = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE);
    const onMotion = () => {
        if (!activeDrag || !canDropInto(activeDrag.entry.item, group.name))
            return 0;
        row.add_css_class('drop-into');
        return Gdk.DragAction.MOVE;
    };
    dropTarget.connect('enter', onMotion);
    dropTarget.connect('motion', onMotion);
    dropTarget.connect('leave', () => clearDropClasses(row));
    dropTarget.connect('drop', () => {
        clearDropClasses(row);
        if (!activeDrag || !canDropInto(activeDrag.entry.item, group.name))
            return false;
        return moveEntry(activeDrag.entry, group, 0);
    });
    row.add_controller(dropTarget);
    return row;
}

function makeDragHandle(entry) {
    const {row, item} = entry;
    const handle = new Gtk.Box({
        valign: Gtk.Align.CENTER,
        css_classes: ['drag-handle'],
        cursor: Gdk.Cursor.new_from_name('grab', null),
    });
    handle.append(new Gtk.Image({icon_name: 'list-drag-handle-symbolic', css_classes: ['dim-label']}));
    labelled(handle, 'Drag to reorder or move');

    const dragSource = new Gtk.DragSource({actions: Gdk.DragAction.MOVE});
    dragSource.connect('prepare', (_source, x, y) => {
        const [ok, pt] = handle.compute_point(row, new Graphene.Point({x, y}));
        activeDrag = {
            entry,
            hotX: ok ? Math.round(pt.x) : Math.round(x),
            hotY: ok ? Math.round(pt.y) : Math.round(y),
        };
        return Gdk.ContentProvider.new_for_value(JSON.stringify({path: item.path, text: item.text}));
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
        const targetGroup = entry.group;
        if (!activeDrag || !canDropInto(activeDrag.entry.item, targetGroup.name))
            return 0;
        clearDropClasses(row);
        if (activeDrag.entry === entry)
            return Gdk.DragAction.MOVE;
        row.add_css_class(y < row.get_height() / 2 ? 'drop-before' : 'drop-after');
        return Gdk.DragAction.MOVE;
    };
    dropTarget.connect('enter', onMotion);
    dropTarget.connect('motion', onMotion);
    dropTarget.connect('leave', () => clearDropClasses(row));
    dropTarget.connect('drop', (_target, _value, _x, y) => {
        clearDropClasses(row);
        const targetGroup = entry.group;
        if (!activeDrag || !canDropInto(activeDrag.entry.item, targetGroup.name))
            return false;
        if (activeDrag.entry === entry)
            return true;
        const before = y < row.get_height() / 2;
        const dragged = activeDrag.entry;
        const sameGroup = dragged.group === targetGroup;
        const fromIdx = targetGroup.entries.indexOf(dragged);
        let targetIdx = targetGroup.entries.indexOf(entry);
        if (sameGroup && fromIdx >= 0 && fromIdx < targetIdx)
            targetIdx -= 1;
        const insertIdx = before ? targetIdx : targetIdx + 1;
        return moveEntry(dragged, targetGroup, insertIdx);
    });
    row.add_controller(dropTarget);
    return handle;
}

function itemRow(item, group, dateGroup) {
    const row = new Gtk.ListBoxRow({activatable: false, selectable: false});
    const entry = {item, row, group};
    const layout = new Gtk.Box({
        orientation: Gtk.Orientation.HORIZONTAL,
        spacing: 12,
        css_classes: ['item-row'],
    });
    row.child = layout;

    layout.append(makeDragHandle(entry));

    const dateLabelClasses = item.date
        ? (item.overdue ? ['numeric', 'overdue-date'] : ['numeric', 'dim-label'])
        : ['caption', 'dim-label'];
    const dateLabel = new Gtk.Label({
        label: item.date || item.state || 'backlog',
        xalign: 0,
        css_classes: dateLabelClasses,
    });
    entry.dateLabel = dateLabel;
    const dateButton = new Gtk.Button({
        valign: Gtk.Align.CENTER,
        focus_on_click: false,
        css_classes: ['flat', 'date-button'],
        cursor: Gdk.Cursor.new_from_name('pointer', null),
        child: dateLabel,
    });
    labelled(dateButton, item.date ? 'Change date' : 'Set due date');
    dateButton.connect('clicked', () => openDatePicker(dateButton, item));
    dateGroup.add_widget(dateButton);
    layout.append(dateButton);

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
        focus_on_click: false,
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

    const removeRow = (args, message) => {
        clearFocusInside(row);
        row.sensitive = false;
        change(args, message);
    };
    if (item.line !== null) {
        const line = [item.path, String(item.line), item.raw];
        actions.append(iconButton('object-select-symbolic', 'Done: change Remind: to Reminded:',
            () => removeRow(['done', ...line], 'Done')));
        actions.append(iconButton('user-trash-symbolic', 'Drop: change Remind: to Dropped:',
            () => removeRow(['drop', ...line], 'Dropped')));
    } else {
        actions.append(iconButton('object-select-symbolic', 'Done: mark Ziba action done',
            () => removeRow(['done', item.path], 'Done')));
        actions.append(iconButton('user-trash-symbolic', 'Drop: mark Ziba action dropped',
            () => removeRow(['drop', item.path], 'Dropped')));
    }
    layout.append(actions);
    return entry;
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
    if (activeDrag || activePopover)
        return;
    if (loading) {
        reloadQueued = true;
        return;
    }
    loading = true;
    try {
        do {
            reloadQueued = false;
            await saving;
            let data;
            try {
                data = JSON.parse(await run(['list', '--json']));
            } catch (e) {
                groupsState = [];
                showStatusPage(new Adw.StatusPage({
                    icon_name: 'dialog-error-symbolic',
                    title: 'Cannot read the reminders',
                    description: GLib.markup_escape_text(e.message, -1),
                }));
                continue;
            }
            const empty = !data.items.length && !data.errors.length && !data.warnings.length;
            if (empty) {
                groupsState = [];
                showStatusPage(new Adw.StatusPage({icon_name: 'object-select-symbolic', title: 'Nothing to remind'}));
                continue;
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

            const hasDated = data.items.some(item => Boolean(item.date));
            const hasUndated = data.items.some(item => !item.date);
            const placeholders = {
                Now: 'Drag items here to focus on them now',
                Next: 'Drag dated items here to move them back',
                Waiting: 'Drag items here that cannot be progressed now',
                Backlog: 'Drag undated items here to move them back',
            };

            for (const name of GROUPS) {
                const items = data.items.filter(item => item.group === name);
                const showEmpty = name === 'Now'
                    || name === 'Waiting'
                    || (name === 'Next' && hasDated)
                    || (name === 'Backlog' && hasUndated);
                if (!items.length && !showEmpty)
                    continue;
                const group = {name, listBox: null, entries: [], emptyRow: null};
                const rows = items.map(item => {
                    const entry = itemRow(item, group, dateGroup);
                    group.entries.push(entry);
                    return entry.row;
                });
                group.emptyRow = makeEmptyDropRow(group, placeholders[name]);
                const sec = section(name, rows.length ? rows : [group.emptyRow]);
                group.listBox = sec.listBox;
                groupsState.push(group);
                content.append(sec.box);
            }
            if (data.errors.length)
                content.append(section('Errors', data.errors.map(problemRow)).box);
            if (data.warnings.length)
                content.append(section('Warnings', data.warnings.map(problemRow)).box);

            // Clear focus before swapping the list so GtkViewport does not scroll to a refocused row.
            clearFocusInside(clamp);
            clamp.child = content;
            if (toasts.child !== scrolled)
                toasts.child = scrolled;
        } while (reloadQueued && !activeDrag && !activePopover);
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
        clamp = new Adw.Clamp({
            maximum_size: CLAMP_MAX_WIDTH,
            tightening_threshold: 480,
        });
        scrolled = new Gtk.ScrolledWindow({
            hscrollbar_policy: Gtk.PolicyType.NEVER,
            vscrollbar_policy: Gtk.PolicyType.AUTOMATIC,
            propagate_natural_height: true,
            max_content_height: MAX_HEIGHT - MIN_HEADER_HEIGHT,
            child: clamp,
        });
        toasts = new Adw.ToastOverlay();
        const view = new Adw.ToolbarView({content: toasts});
        view.add_top_bar(header);
        window.content = view;
        // The memos change outside this window: read them again each time it comes to the front.
        window.connect('notify::is-active', () => {
            if (window.is_active && !activeDrag && !activePopover)
                load();
        });
    }
    await load();
    window.present();
});

System.exit(await app.runAsync([System.programInvocationName, ...ARGV]));
