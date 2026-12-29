#!/usr/bin/python3
"""Show reminders from `Remind:` lines in ~/daybook and from open Ziba action cards.

A line `Remind: YYYY-MM-DD [HH:MM] <text>` at the start of a line in a daybook memo is an
item. Change `Remind:` to `Reminded:` to close it. Change the date to postpone it.
`list --json` is the interface for the user interfaces: they show its items and change
a memo or the display order only with `done`, `postpone` and `reorder`.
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
from datetime import date, datetime, time
from pathlib import Path

HOME = Path.home()
DAYBOOK = HOME / "daybook"
ACTIONS = HOME / "knowledge-base/wiki/actions"
STATE = HOME / ".local/state/torni"
APP_ID = "pet.repo.torni"
NOTIFY_SEND = "/usr/bin/notify-send"
NOTIFY_TIMEOUT = 10
MAX_SHOWN = 5
DEFAULT_TIME = time(9, 0)
OPEN_STATES = {"inbox", "next", "doing", "waiting", "blocked"}

REMIND = re.compile(r"(?:- )?Remind:(.*)")
REMINDED = re.compile(r"(?:- )?Reminded:")
REMIND_REST = re.compile(r"\s*(\S*)(?:\s+(\d{1,2}:\d{2})(?!\S))?\s*(.*)")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


@dataclass(frozen=True, order=True)
class Item:
    when: datetime
    text: str
    path: Path
    # The line in the memo, so that `done` and `postpone` can change it. None for a Ziba card.
    line: int | None = field(default=None, compare=False)
    raw: str | None = field(default=None, compare=False)

    def key(self) -> tuple[str, str, str, str]:
        return str(self.path), f"{self.when:%Y-%m-%d}", f"{self.when:%H:%M}", self.text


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


def parse_remind(rest: str) -> tuple[datetime, str]:
    """Return the time and the text after `Remind:`, or raise ValueError."""
    day, clock, text = REMIND_REST.fullmatch(rest).groups()
    when = datetime.combine(parse_date(day), time.fromisoformat(clock.zfill(5)) if clock else DEFAULT_TIME)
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
        if REMINDED.match(line):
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
    if lines[0] != "---":
        return {}
    fields = {}
    for line in lines[1:]:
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
    if card.get("state") not in OPEN_STATES or "due" not in card:
        return
    try:
        day = parse_date(card["due"])
    except ValueError as e:
        scan.errors.append(Problem(path, None, f"wrong due: {e}"))
        return
    scan.items.append(Item(datetime.combine(day, DEFAULT_TIME), card.get("title") or path.stem, path))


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


def ordered(items: list[Item], order: dict[tuple[str, str, str, str], int] | None = None) -> list[Item]:
    if not order:
        return sorted(items)
    return sorted(items, key=lambda item: (item.key() not in order, order.get(item.key(), 0), item))


def groups(items: list[Item], now: datetime,
           order: dict[tuple[str, str, str, str], int] | None = None) -> dict[str, list[Item]]:
    result = {"Overdue": [], "Due": [], "Next": []}
    for item in ordered(items, order):
        if item.when > now:
            result["Next"].append(item)
        else:
            result["Overdue" if item.when.date() < now.date() else "Due"].append(item)
    return result


def show(item: Item) -> str:
    return f"{item.when:%Y-%m-%d %H:%M} {item.text}"


def list_items(result: Scan, now: datetime, order: dict[tuple[str, str, str, str], int] | None = None) -> None:
    sections = {title: [f"{show(i)}  {i.path}" for i in items]
                for title, items in groups(result.items, now, order).items()}
    sections |= {"Errors": result.errors, "Warnings": result.warnings}
    for title, lines in sections.items():
        if lines:
            print(title, *(f"  {line}" for line in lines), sep="\n")


def to_json(result: Scan, now: datetime, order: dict[tuple[str, str, str, str], int] | None = None) -> dict:
    items = [
        {"group": group, "date": f"{i.when:%Y-%m-%d}", "time": f"{i.when:%H:%M}", "text": i.text,
         "path": str(i.path), "line": i.line, "raw": i.raw}
        for group, members in groups(result.items, now, order).items() for i in members
    ]
    problems = lambda ps: [{"path": str(p.path), "line": p.line, "message": p.message} for p in ps]
    return {"items": items, "errors": problems(result.errors), "warnings": problems(result.warnings)}


def edit_line(path: Path, number: int, raw: str, change: Callable[[str], str]) -> None:
    """Replace the `Remind:` line `raw` at line `number`. Raise ValueError if the line changed."""
    with open(path, encoding="utf-8", newline="") as f:
        lines = f.read().split("\n")
    old = lines[number - 1].rstrip("\r") if 0 < number <= len(lines) else None
    if old != raw or not REMIND.match(old):
        raise ValueError(f"{path}:{number} is not the line {raw!r} now. Read the list again.")
    lines[number - 1] = change(old) + lines[number - 1][len(old):]
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write("\n".join(lines))
    shutil.copymode(path, tmp)
    os.replace(tmp, path)


def done(path: Path, number: int, raw: str) -> None:
    edit_line(path, number, raw, lambda line: line.replace("Remind:", "Reminded:", 1))


def postpone(path: Path, number: int, raw: str, day: str) -> None:
    def change(line: str) -> str:
        m = REMIND.match(line)
        when, text = parse_remind(m[1])
        return f"{line[:m.start(1)]} {parse_date(day)} {when:%H:%M} {text}"

    edit_line(path, number, raw, change)


def open_state(state: Path) -> sqlite3.Connection:
    """Open the notification state. A damaged database moves to torni.db.broken."""
    state.mkdir(parents=True, exist_ok=True)
    path = state / "torni.db"
    for attempt in range(2):
        db = sqlite3.connect(path, timeout=30, isolation_level=None)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS shown (path TEXT, date TEXT, time TEXT, text TEXT,"
                       " shown TEXT NOT NULL, PRIMARY KEY (path, date, time, text))")
            db.execute("CREATE TABLE IF NOT EXISTS item_order (path TEXT, date TEXT, time TEXT, text TEXT,"
                       " position INTEGER NOT NULL, PRIMARY KEY (path, date, time, text))")
            return db
        except sqlite3.DatabaseError:
            db.close()
            if attempt:
                raise
            path.replace(path.with_name("torni.db.broken"))


def read_order(state: Path) -> dict[tuple[str, str, str, str], int]:
    """Read the saved display order from SQLite. Return an empty map if none exists."""
    path = state / "torni.db"
    if not path.exists():
        return {}
    try:
        with closing(sqlite3.connect(path, timeout=30)) as db:
            rows = db.execute("SELECT path, date, time, text, position FROM item_order").fetchall()
    except sqlite3.DatabaseError:
        return {}
    return {row[:4]: row[4] for row in rows}


def save_order(state: Path, keys: list[tuple[str, str, str, str]]) -> None:
    """Save the display order of items to SQLite."""
    with closing(open_state(state)) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM item_order")
        db.executemany(
            "INSERT OR REPLACE INTO item_order VALUES (?, ?, ?, ?, ?)",
            [(*key, position) for position, key in enumerate(keys)],
        )
        db.execute("COMMIT")


def parse_order_json(raw: str) -> list[tuple[str, str, str, str]]:
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("expected a JSON list of items")
    keys = []
    for entry in data:
        if not isinstance(entry, dict):
            raise ValueError("each entry must be a JSON object")
        values = tuple(entry.get(k) for k in ("path", "date", "time", "text"))
        if not all(isinstance(v, str) for v in values):
            raise ValueError("each entry needs string fields: path, date, time, text")
        keys.append(values)
    return keys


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


def notify(result: Scan, now: datetime, state: Path, notify_send: str, session: Callable[[], bool]) -> int:
    """Show the due items that have not shown today. Return the exit code."""
    if not session():
        return 0
    with closing(open_state(state)) as db:
        # The write lock stops a second run until this run commits. A close without commit rolls back.
        db.execute("BEGIN IMMEDIATE")
        shown = {row[:4]: row[4] for row in db.execute("SELECT path, date, time, text, shown FROM shown")}
        order = {row[:4]: row[4] for row in db.execute("SELECT path, date, time, text, position FROM item_order")}
        today = f"{now:%Y-%m-%d}"
        due = ordered([i for i in result.items if i.when <= now and shown.get(i.key()) != today], order)
        if not due:
            return 0
        if not send(notify_send, due):
            return 1
        current = {i.key() for i in result.items}
        db.executemany("DELETE FROM shown WHERE path = ? AND date = ? AND time = ? AND text = ?",
                       [key for key in shown if key not in current])
        db.executemany("INSERT OR REPLACE INTO shown VALUES (?, ?, ?, ?, ?)", [(*i.key(), today) for i in due])
        db.execute("COMMIT")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="print the items, the errors and the warnings").add_argument(
        "--json", action="store_true", help="print JSON for a user interface")
    commands.add_parser("notify", help="show one desktop notification for the due items")
    commands.add_parser("reorder", help="save the display order of items from JSON on stdin")
    for name, help in (("done", "change Remind: to Reminded:"), ("postpone", "change the date of the line")):
        command = commands.add_parser(name, help=help)
        command.add_argument("path", type=Path)
        command.add_argument("line", type=int)
        command.add_argument("raw", help="the line as `list --json` gave it")
        if name == "postpone":
            command.add_argument("date", help="the new date YYYY-MM-DD")
    args = parser.parse_args()

    try:
        if args.command == "done":
            done(args.path, args.line, args.raw)
            return 0
        if args.command == "postpone":
            postpone(args.path, args.line, args.raw, args.date)
            return 0
        if args.command == "reorder":
            save_order(STATE, parse_order_json(sys.stdin.read()))
            return 0
    except (OSError, ValueError) as e:
        print(f"torni: {e}", file=sys.stderr)
        return 1

    now = datetime.now()
    result = scan(DAYBOOK, ACTIONS, now.date())
    if args.command == "notify":
        return notify(result, now, STATE, NOTIFY_SEND, session_active)
    order = read_order(STATE)
    if args.json:
        json.dump(to_json(result, now, order), sys.stdout, ensure_ascii=False)
    else:
        list_items(result, now, order)
    return 0


if __name__ == "__main__":
    sys.exit(main())
