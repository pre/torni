#!/usr/bin/python3
"""Show reminders from `Remind:` lines in ~/daybook and from open Ziba action cards.

A line `Remind: YYYY-MM-DD [HH:MM] <text>` at the start of a line in a daybook memo is an
item. Change `Remind:` to `Reminded:` to close it. Change the date to postpone it.
"""

import argparse
import fcntl
import html
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path

HOME = Path.home()
DAYBOOK = HOME / "daybook"
ACTIONS = HOME / "knowledge-base/wiki/actions"
STATE = HOME / ".local/state/daybook-remind"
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

    def key(self) -> tuple[str, str, str, str]:
        return str(self.path), f"{self.when:%Y-%m-%d}", f"{self.when:%H:%M}", self.text


@dataclass
class Scan:
    items: list[Item] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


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
        scan.errors.append(f"{path} cannot read: {e}")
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
                scan.items.append(Item(*parse_remind(m[1]), path))
            except ValueError as e:
                scan.errors.append(f"{path}:{number} {e}: {line}")
    if not has_line and ISO_DATE.match(path.name):
        try:
            if date.fromisoformat(path.name[:10]) > today:
                scan.warnings.append(f"{path} has a future date in its name and no Remind: line")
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
        scan.errors.append(f"{path} wrong due: {e}")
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


def groups(items: list[Item], now: datetime) -> dict[str, list[Item]]:
    result = {"Overdue": [], "Due": [], "Next": []}
    for item in sorted(items):
        if item.when > now:
            result["Next"].append(item)
        else:
            result["Overdue" if item.when.date() < now.date() else "Due"].append(item)
    return result


def show(item: Item) -> str:
    return f"{item.when:%Y-%m-%d %H:%M} {item.text}"


def list_items(result: Scan, now: datetime) -> None:
    sections = {title: [f"{show(i)}  {i.path}" for i in items] for title, items in groups(result.items, now).items()}
    sections |= {"Errors": result.errors, "Warnings": result.warnings}
    for title, lines in sections.items():
        if lines:
            print(title, *(f"  {line}" for line in lines), sep="\n")


def load_state(path: Path) -> dict[tuple, str]:
    try:
        return {(e["path"], e["date"], e["time"], e["text"]): e["shown"] for e in json.loads(path.read_text("utf-8"))}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def write_state(path: Path, shown: dict[tuple, str]) -> None:
    entries = [dict(zip(("path", "date", "time", "text"), key), shown=day) for key, day in sorted(shown.items())]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(entries, indent=1, ensure_ascii=False) + "\n", "utf-8")
    os.replace(tmp, path)


def send(notify_send: str, items: list[Item]) -> bool:
    lines = [f"{show(i)}\n{i.path}" for i in items[:MAX_SHOWN]]
    if len(items) > MAX_SHOWN:
        lines.append(f"{len(items) - MAX_SHOWN} more")
    summary = f"Daybook: {len(items)} reminder" + ("s" if len(items) > 1 else "")
    # GNOME reads the body as markup: escape it so that the text shows as it is.
    body = html.escape("\n\n".join(lines), quote=False)
    try:
        command = [notify_send, "-u", "critical", "-a", "daybook", "--", summary, body]
        return subprocess.run(command, timeout=NOTIFY_TIMEOUT).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def session_active() -> bool:
    return subprocess.run(["systemctl", "--user", "is-active", "--quiet", "graphical-session.target"]).returncode == 0


def notify(result: Scan, now: datetime, state: Path, notify_send: str, session: Callable[[], bool]) -> int:
    """Show the due items that have not shown today. Return the exit code."""
    if not session():
        return 0
    state.mkdir(parents=True, exist_ok=True)
    with open(state / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        shown = load_state(state / "shown.json")
        today = f"{now:%Y-%m-%d}"
        due = [i for i in result.items if i.when <= now and shown.get(i.key()) != today]
        if not due:
            return 0
        if not send(notify_send, due):
            return 1
        current = {i.key() for i in result.items}
        shown = {k: v for k, v in shown.items() if k in current} | {i.key(): today for i in due}
        write_state(state / "shown.json", shown)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["list", "notify"])
    args = parser.parse_args()
    now = datetime.now()
    result = scan(DAYBOOK, ACTIONS, now.date())
    if args.command == "list":
        list_items(result, now)
        return 0
    return notify(result, now, STATE, NOTIFY_SEND, session_active)


if __name__ == "__main__":
    sys.exit(main())
