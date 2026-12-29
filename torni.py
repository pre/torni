#!/usr/bin/python3
"""Show reminders from `Remind:` lines in ~/daybook and from open Ziba action cards.

A line `Remind: YYYY-MM-DD [HH:MM] <text>` at the start of a line in a daybook memo is an
item. Only the date `YYYY-MM-DD` matters; any clock time on an older line is ignored.
Change `Remind:` to `Reminded:` to close it, or to `Dropped:` to drop it without doing it.
Change the date to postpone it.
Open Ziba action cards from ~/knowledge-base/wiki/actions/ also appear: cards with state
`waiting` or `blocked` go to `Waiting`, other dated cards go to `Next`, and other undated
cards go to `Backlog`. Dragging an item into `Now` or `Waiting`, or reordering items,
persists in SQLite; dragging a Ziba card into or out of `Waiting` also updates its state.
`list --json` is the interface for the user interfaces: they show its items and change
a memo, a card or the display order only with `done`, `drop`, `postpone`, `set-due`,
`set-state` and `reorder`.
"""

import argparse
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path

HOME = Path.home()
DAYBOOK = HOME / "daybook"
KB_ROOT = HOME / "knowledge-base"
ACTIONS = KB_ROOT / "wiki/actions"
STATE = HOME / ".local/state/torni"
APP_ID = "pet.repo.torni"
NOTIFY_SEND = "/usr/bin/notify-send"
NOTIFY_TIMEOUT = 10
MAX_SHOWN = 5
OPEN_STATES = {"inbox", "next", "doing", "waiting", "blocked"}
WAITING_STATES = {"waiting", "blocked"}
CARD_STATES = OPEN_STATES | {"done", "dropped"}
STATE_RANK = {"doing": 0, "next": 1, "inbox": 2, "waiting": 3, "blocked": 4}
PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}
GROUPS = ("Now", "Next", "Waiting", "Backlog")

REMIND = re.compile(r"(?:- )?Remind:(.*)")
CLOSED_LINE = re.compile(r"(?:- )?(?:Reminded|Dropped):")
REMIND_REST = re.compile(r"\s*(\S*)(?:\s+(\d{1,2}:\d{2})(?!\S))?\s*(.*)")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


@dataclass(frozen=True)
class Item:
    when: date | None
    text: str
    path: Path
    # The line in the memo, so that `done` and `postpone` can change it. None for a Ziba card.
    line: int | None = None
    raw: str | None = None
    state: str | None = None
    priority: str | None = None

    def sort_key(self) -> tuple:
        if self.when is not None:
            return (0, self.when.toordinal(), self.text, str(self.path))
        return (
            1,
            STATE_RANK.get(self.state or "", 99),
            PRIORITY_RANK.get(self.priority or "normal", 1),
            self.text,
            str(self.path),
        )

    def __lt__(self, other: "Item") -> bool:
        return self.sort_key() < other.sort_key()

    def layout_key(self) -> tuple[str, str]:
        return str(self.path), self.text

    def shown_key(self) -> tuple[str, str, str, str]:
        return str(self.path), f"{self.when:%Y-%m-%d}" if self.when else "", "", self.text


@dataclass(frozen=True)
class Problem:
    path: Path
    line: int | None
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line} {self.message}" if self.line else f"{self.path} {self.message}"


@dataclass
class Scan:
    items: list[Item] = field(default_factory=list)
    errors: list[Problem] = field(default_factory=list)
    warnings: list[Problem] = field(default_factory=list)


def parse_date(text: str) -> date:
    if not ISO_DATE.fullmatch(text):
        raise ValueError(f"no date YYYY-MM-DD in {text!r}")
    return date.fromisoformat(text)


def parse_remind(rest: str) -> tuple[date, str]:
    """Return the date and the text after `Remind:`, or raise ValueError."""
    day, clock, text = REMIND_REST.fullmatch(rest).groups()
    when = parse_date(day)
    if clock:
        time.fromisoformat(clock.zfill(5))
    if not text.strip():
        raise ValueError("no text")
    return when, text.strip()


def read(path: Path, scan: Scan) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        scan.errors.append(Problem(path, None, f"cannot read: {e}"))
        return None


def scan_memo(path: Path, text: str, today: date, scan: Scan) -> None:
    fence = None
    has_line = False
    for number, line in enumerate(text.split("\n"), 1):
        if mark := FENCE.match(line):
            if fence is None:
                fence = mark[1]
            elif mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not mark[2].strip():
                fence = None
            continue
        if fence:
            continue
        if CLOSED_LINE.match(line):
            has_line = True
        elif m := REMIND.match(line):
            has_line = True
            try:
                scan.items.append(Item(*parse_remind(m[1]), path, number, line))
            except ValueError as e:
                scan.errors.append(Problem(path, number, f"{e}: {line}"))
    if not has_line and ISO_DATE.match(path.name):
        try:
            if date.fromisoformat(path.name[:10]) > today:
                scan.warnings.append(Problem(path, None, "has a future date in its name and no Remind: line"))
        except ValueError:
            pass


def front_matter(text: str) -> dict[str, str]:
    lines = text.split("\n")
    if lines[0].rstrip("\r") != "---":
        return {}
    fields = {}
    for line in lines[1:]:
        line = line.rstrip("\r")
        if line == "---":
            break
        key, sep, value = line.partition(":")
        if sep and key and not key[0].isspace():
            value = value.strip()
            if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            fields[key] = value
    return fields


def scan_card(path: Path, text: str, scan: Scan) -> None:
    card = front_matter(text)
    state = card.get("state")
    if state not in OPEN_STATES:
        return
    day: date | None = None
    if card.get("due"):
        try:
            day = parse_date(card["due"])
        except ValueError as e:
            scan.errors.append(Problem(path, None, f"wrong due: {e}"))
            return
    scan.items.append(Item(
        day,
        card.get("title") or path.stem,
        path,
        state=state,
        priority=card.get("priority") or "normal",
    ))


def scan(daybook: Path, actions: Path, today: date) -> Scan:
    result = Scan()
    for directory, subdirs, files in os.walk(daybook):
        subdirs[:] = sorted(d for d in subdirs if not d.startswith("."))
        for name in sorted(files):
            path = Path(directory, name)
            if name.endswith(".md") and (text := read(path, result)) is not None:
                scan_memo(path, text, today, result)
    for path in sorted(actions.glob("*.md")):
        if (text := read(path, result)) is not None:
            scan_card(path, text, result)
    result.items.sort()
    return result


def ordered(
    items: list[Item],
    layout: dict[tuple[str, str], tuple[str, int]] | None = None,
) -> list[Item]:
    if not layout:
        return sorted(items)
    return sorted(
        items,
        key=lambda item: (item.layout_key() not in layout, layout.get(item.layout_key(), ("", 0))[1], item.sort_key()),
    )


def item_group(item: Item, saved_group: str) -> str:
    if item.line is None:
        if item.state in WAITING_STATES:
            return "Waiting"
        if saved_group == "Now":
            return "Now"
        return "Next" if item.when is not None else "Backlog"
    if saved_group in ("Now", "Waiting"):
        return saved_group
    return "Next"


def groups(
    items: list[Item],
    layout: dict[tuple[str, str], tuple[str, int]] | None = None,
) -> dict[str, list[Item]]:
    result = {name: [] for name in GROUPS}
    layout = layout or {}
    for item in items:
        saved_group, _ = layout.get(item.layout_key(), ("", 0))
        result[item_group(item, saved_group)].append(item)
    for name in GROUPS:
        result[name] = ordered(result[name], layout)
    return result


def show(item: Item) -> str:
    prefix = f"{item.when:%Y-%m-%d}" if item.when else f"[{item.state or 'backlog'}]"
    return f"{prefix} {item.text}"


def list_items(
    result: Scan,
    layout: dict[tuple[str, str], tuple[str, int]] | None = None,
) -> None:
    sections = {
        title: [f"{show(i)}  {i.path}" for i in items]
        for title, items in groups(result.items, layout).items()
    }
    sections |= {"Errors": result.errors, "Warnings": result.warnings}
    for title, lines in sections.items():
        if lines:
            print(title, *(f"  {line}" for line in lines), sep="\n")


def to_json(
    result: Scan,
    today: date,
    layout: dict[tuple[str, str], tuple[str, int]] | None = None,
) -> dict:
    items = [
        {
            "group": group,
            "date": f"{i.when:%Y-%m-%d}" if i.when else None,
            "overdue": i.when is not None and i.when < today,
            "due": group != "Waiting" and i.when is not None and i.when <= today,
            "source": "daybook" if i.line is not None else "ziba",
            "state": i.state,
            "text": i.text,
            "path": str(i.path),
            "line": i.line,
            "raw": i.raw,
        }
        for group, members in groups(result.items, layout).items()
        for i in members
    ]
    problems = lambda ps: [{"path": str(p.path), "line": p.line, "message": p.message} for p in ps]
    return {"items": items, "errors": problems(result.errors), "warnings": problems(result.warnings)}


def atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    shutil.copymode(path, tmp)
    os.replace(tmp, path)


def edit_line(path: Path, number: int, raw: str, change: Callable[[str], str]) -> None:
    """Replace the `Remind:` line `raw` at line `number`. Raise ValueError if the line changed."""
    with open(path, encoding="utf-8", newline="") as f:
        lines = f.read().split("\n")
    old = lines[number - 1].rstrip("\r") if 0 < number <= len(lines) else None
    if old != raw or not REMIND.match(old):
        raise ValueError(f"{path}:{number} is not the line {raw!r} now. Read the list again.")
    lines[number - 1] = change(old) + lines[number - 1][len(old):]
    atomic_write(path, "\n".join(lines))


def done(path: Path, number: int, raw: str) -> None:
    edit_line(path, number, raw, lambda line: line.replace("Remind:", "Reminded:", 1))


def drop(path: Path, number: int, raw: str) -> None:
    edit_line(path, number, raw, lambda line: line.replace("Remind:", "Dropped:", 1))


def postpone(path: Path, number: int, raw: str, day: str) -> None:
    def change(line: str) -> str:
        m = REMIND.match(line)
        _, text = parse_remind(m[1])
        return f"{line[:m.start(1)]} {parse_date(day)} {text}"

    edit_line(path, number, raw, change)


def kb_owner(kb_root: Path) -> str:
    try:
        data = json.loads((kb_root / ".kb.json").read_text(encoding="utf-8"))
        owner = data.get("owner")
        if isinstance(owner, str) and owner.strip():
            return owner.strip()
    except (OSError, ValueError):
        pass
    return os.environ.get("USER") or "owner"


def set_card_state(path: Path, state: str, kb_root: Path = KB_ROOT) -> None:
    """Change a Ziba action card state through Ziba's `kb action set` verb."""
    if state not in CARD_STATES:
        raise ValueError(f"unknown state {state!r}")
    resolved_actions = (kb_root / "wiki/actions").resolve()
    resolved_path = path.resolve()
    if resolved_path.parent != resolved_actions or not resolved_path.is_file():
        raise ValueError(f"{path} is not an action card in {resolved_actions}")
    tools = kb_root / "tools"
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(tools), env.get("PYTHONPATH", "")) if p)
    owner = kb_owner(kb_root)
    cmd = [
        sys.executable, "-m", "kb", "--root", str(kb_root),
        "action", "set", f"/wiki/actions/{resolved_path.name}", state,
        "--by", f"human:{owner}",
    ]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        raise ValueError(proc.stderr.strip() or proc.stdout.strip() or "kb action set failed")


def done_card(path: Path, kb_root: Path = KB_ROOT) -> None:
    """Mark a Ziba action card done through Ziba's `kb action set` verb."""
    set_card_state(path, "done", kb_root=kb_root)


def drop_card(path: Path, kb_root: Path = KB_ROOT) -> None:
    """Mark a Ziba action card dropped through Ziba's `kb action set` verb."""
    set_card_state(path, "dropped", kb_root=kb_root)


def set_due(path: Path, day: str) -> None:
    """Set or clear the `due:` date in a Ziba action card's YAML frontmatter."""
    iso = f"{parse_date(day):%Y-%m-%d}" if day else ""
    with open(path, encoding="utf-8", newline="") as f:
        lines = f.read().split("\n")
    if not lines or lines[0].rstrip("\r") != "---":
        raise ValueError(f"{path} has no YAML frontmatter")
    end = None
    for idx in range(1, len(lines)):
        if lines[idx].rstrip("\r") == "---":
            end = idx
            break
    if end is None:
        raise ValueError(f"{path} has unclosed YAML frontmatter")
    cr = "\r" if lines[0].endswith("\r") else ""
    due_idx = next((i for i in range(1, end) if lines[i].startswith("due:")), None)
    if not iso:
        if due_idx is None:
            return
        del lines[due_idx]
    elif due_idx is not None:
        lines[due_idx] = f"due: {iso}{cr}"
    else:
        insert_at = end
        for key in ("origin:", "priority:", "state:"):
            found = next((i for i in range(1, end) if lines[i].startswith(key)), None)
            if found is not None:
                insert_at = found + 1
                break
        lines.insert(insert_at, f"due: {iso}{cr}")
    atomic_write(path, "\n".join(lines))


def open_state(state: Path) -> sqlite3.Connection:
    """Open the notification and layout state. A damaged database moves to torni.db.broken."""
    state.mkdir(parents=True, exist_ok=True)
    path = state / "torni.db"
    for attempt in range(2):
        db = sqlite3.connect(path, timeout=30, isolation_level=None)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS shown (path TEXT, date TEXT, time TEXT, text TEXT,"
                       " shown TEXT NOT NULL, PRIMARY KEY (path, date, time, text))")
            db.execute("CREATE TABLE IF NOT EXISTS item_layout (path TEXT, text TEXT, group_name TEXT NOT NULL,"
                       " position INTEGER NOT NULL, PRIMARY KEY (path, text))")
            return db
        except sqlite3.DatabaseError:
            db.close()
            if attempt:
                raise
            path.replace(path.with_name("torni.db.broken"))


def read_layout(state: Path) -> dict[tuple[str, str], tuple[str, int]]:
    """Read the saved group assignments and display order from SQLite."""
    path = state / "torni.db"
    if not path.exists():
        return {}
    try:
        with closing(sqlite3.connect(path, timeout=30)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "item_layout" in tables:
                rows = db.execute("SELECT path, text, group_name, position FROM item_layout").fetchall()
                if rows:
                    return {(r[0], r[1]): (r[2], r[3]) for r in rows}
            if "item_order" in tables:
                rows = db.execute("SELECT path, text, position FROM item_order").fetchall()
                return {(r[0], r[1]): ("", r[2]) for r in rows}
            return {}
    except sqlite3.DatabaseError:
        return {}


def save_layout(state: Path, entries: list[tuple[str, str, str]]) -> None:
    """Save the group assignments and display order of items to SQLite."""
    with closing(open_state(state)) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM item_layout")
        db.executemany(
            "INSERT OR REPLACE INTO item_layout VALUES (?, ?, ?, ?)",
            [(path, text, group, position) for position, (path, text, group) in enumerate(entries)],
        )
        db.execute("COMMIT")


def parse_layout_json(raw: str) -> list[tuple[str, str, str]]:
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("expected a JSON list of items")
    entries = []
    for entry in data:
        if not isinstance(entry, dict):
            raise ValueError("each entry must be a JSON object")
        path = entry.get("path")
        text = entry.get("text")
        group = entry.get("group", "")
        if not isinstance(path, str) or not isinstance(text, str) or not isinstance(group, str):
            raise ValueError("each entry needs string fields: path, text (and optional group)")
        if group and group not in GROUPS:
            raise ValueError(f"unknown group {group!r}")
        entries.append((path, text, group))
    return entries


def send(notify_send: str, items: list[Item]) -> bool:
    lines = [f"{show(i)}\n{i.path}" for i in items[:MAX_SHOWN]]
    if len(items) > MAX_SHOWN:
        lines.append(f"{len(items) - MAX_SHOWN} more")
    summary = f"Torni: {len(items)} reminder" + ("s" if len(items) > 1 else "")
    # GNOME reads the body as markup: escape it so that the text shows as it is.
    body = html.escape("\n\n".join(lines), quote=False)
    command = [notify_send, "-u", "critical", "-a", "torni", "-h", f"string:desktop-entry:{APP_ID}",
               "--", summary, body]
    try:
        return subprocess.run(command, timeout=NOTIFY_TIMEOUT).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def session_active() -> bool:
    return subprocess.run(["systemctl", "--user", "is-active", "--quiet", "graphical-session.target"]).returncode == 0


def notify(result: Scan, today: date, state: Path, notify_send: str, session: Callable[[], bool]) -> int:
    """Show the due dated items that have not shown today. Return the exit code."""
    if not session():
        return 0
    with closing(open_state(state)) as db:
        # The write lock stops a second run until this run commits. A close without commit rolls back.
        db.execute("BEGIN IMMEDIATE")
        shown = {row[:4]: row[4] for row in db.execute("SELECT path, date, time, text, shown FROM shown")}
        layout = {
            (row[0], row[1]): (row[2], row[3])
            for row in db.execute("SELECT path, text, group_name, position FROM item_layout")
        }
        day_str = f"{today:%Y-%m-%d}"
        due = ordered(
            [
                i for i in result.items
                if i.when is not None
                and i.when <= today
                and item_group(i, layout.get(i.layout_key(), ("", 0))[0]) != "Waiting"
                and shown.get(i.shown_key()) != day_str
            ],
            layout,
        )
        if not due:
            return 0
        if not send(notify_send, due):
            return 1
        current = {i.shown_key() for i in result.items if i.when is not None}
        db.executemany("DELETE FROM shown WHERE path = ? AND date = ? AND time = ? AND text = ?",
                       [key for key in shown if key not in current])
        db.executemany("INSERT OR REPLACE INTO shown VALUES (?, ?, ?, ?, ?)", [(*i.shown_key(), day_str) for i in due])
        db.execute("COMMIT")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="print the items, the errors and the warnings").add_argument(
        "--json", action="store_true", help="print JSON for a user interface")
    commands.add_parser("notify", help="show one desktop notification for the due items")
    commands.add_parser("reorder", help="save the group assignments and display order from JSON on stdin")
    done_cmd = commands.add_parser("done", help="close a daybook Remind: line or a Ziba action card")
    done_cmd.add_argument("path", type=Path)
    done_cmd.add_argument("line", type=int, nargs="?")
    done_cmd.add_argument("raw", nargs="?", help="the line as `list --json` gave it")
    drop_cmd = commands.add_parser("drop", help="drop a daybook Remind: line or a Ziba action card")
    drop_cmd.add_argument("path", type=Path)
    drop_cmd.add_argument("line", type=int, nargs="?")
    drop_cmd.add_argument("raw", nargs="?", help="the line as `list --json` gave it")
    postpone_cmd = commands.add_parser("postpone", help="change the date of a daybook Remind: line")
    postpone_cmd.add_argument("path", type=Path)
    postpone_cmd.add_argument("line", type=int)
    postpone_cmd.add_argument("raw", help="the line as `list --json` gave it")
    postpone_cmd.add_argument("date", help="the new date YYYY-MM-DD")
    set_due_cmd = commands.add_parser("set-due", help="set or clear the due date of a Ziba action card")
    set_due_cmd.add_argument("path", type=Path)
    set_due_cmd.add_argument("date", nargs="?", default="", help="YYYY-MM-DD, or omit to clear")
    set_state_cmd = commands.add_parser("set-state", help="change the state of a Ziba action card")
    set_state_cmd.add_argument("path", type=Path)
    set_state_cmd.add_argument("state", choices=sorted(OPEN_STATES))
    args = parser.parse_args()

    try:
        if args.command == "done":
            if args.line is None and args.raw is None:
                done_card(args.path)
            elif args.line is not None and args.raw is not None:
                done(args.path, args.line, args.raw)
            else:
                raise ValueError("done takes either <path> (Ziba card) or <path> <line> <raw> (daybook)")
            return 0
        if args.command == "drop":
            if args.line is None and args.raw is None:
                drop_card(args.path)
            elif args.line is not None and args.raw is not None:
                drop(args.path, args.line, args.raw)
            else:
                raise ValueError("drop takes either <path> (Ziba card) or <path> <line> <raw> (daybook)")
            return 0
        if args.command == "postpone":
            postpone(args.path, args.line, args.raw, args.date)
            return 0
        if args.command == "set-due":
            set_due(args.path, args.date)
            return 0
        if args.command == "set-state":
            set_card_state(args.path, args.state)
            return 0
        if args.command == "reorder":
            save_layout(STATE, parse_layout_json(sys.stdin.read()))
            return 0
    except (OSError, ValueError) as e:
        print(f"torni: {e}", file=sys.stderr)
        return 1

    today = date.today()
    result = scan(DAYBOOK, ACTIONS, today)
    if args.command == "notify":
        return notify(result, today, STATE, NOTIFY_SEND, session_active)
    layout = read_layout(STATE)
    if args.json:
        json.dump(to_json(result, today, layout), sys.stdout, ensure_ascii=False)
    else:
        list_items(result, layout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
