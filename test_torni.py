import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import torni as dr

NOW = datetime(2026, 12, 3, 9, 0)


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.daybook = self.root / "daybook"
        self.actions = self.root / "kb/wiki/actions"
        self.state = self.root / "state"
        self.daybook.mkdir()
        self.actions.mkdir(parents=True)

    def memo(self, name, text):
        path = self.daybook / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def scan(self, today=NOW.date()):
        return dr.scan(self.daybook, self.actions, today)


class LineTest(Fixture):
    def test_reads_line_with_and_without_time_and_with_dash(self):
        path = self.memo("a/memo.md", "Remind: 2026-12-03 13:30 With time\n- Remind: 2026-12-04 No time\n")
        s = self.scan()
        self.assertEqual(s.errors, [])
        self.assertEqual(s.items, [
            dr.Item(datetime(2026, 12, 3, 13, 30), "With time", path),
            dr.Item(datetime(2026, 12, 4, 9, 0), "No time", path),
        ])

    def test_ignores_lines_in_fences_in_quotes_and_in_the_middle(self):
        path = self.memo("memo.md", (
            "```md\nRemind: 2026-12-03 In a fence\n```\n"
            "~~~~\n```\nRemind: 2026-12-03 In a tilde fence\n~~~~\n"
            "> Remind: 2026-12-03 In a quote\n"
            "Text Remind: 2026-12-03 In a line\n"
            "Remind: 2026-12-03 After the fences\n"
        ))
        s = self.scan()
        self.assertEqual(s.errors, [])
        self.assertEqual(s.items, [dr.Item(datetime(2026, 12, 3, 9, 0), "After the fences", path)])

    def test_reminded_and_done_are_not_items(self):
        self.memo("memo.md", "Reminded: 2026-12-03 Closed\nDone: 2026-12-03 Other use\n")
        s = self.scan()
        self.assertEqual((s.items, s.errors), ([], []))

    def test_wrong_lines_are_errors_with_path_and_line_number(self):
        path = self.memo("memo.md", (
            "# Title\n"
            "Remind: 2026-02-30 Wrong date\n"
            "Remind: Tomorrow no date\n"
            "Remind: 2026-12-03 10:00\n"
            "Remind: 2026-12-03 25:00 Wrong time\n"
        ))
        s = self.scan()
        self.assertEqual(s.items, [])
        self.assertEqual([str(e).split(" ")[0] for e in s.errors], [f"{path}:{n}" for n in (2, 3, 4, 5)])


class FileTest(Fixture):
    def test_file_that_is_not_utf8_is_an_error(self):
        path = self.daybook / "latin1.md"
        path.write_bytes(b"Remind: 2026-12-03 K\xe4ynti\n")
        s = self.scan()
        self.assertEqual(s.items, [])
        self.assertEqual(len(s.errors), 1)
        self.assertTrue(str(s.errors[0]).startswith(f"{path} "))

    def test_file_that_goes_away_is_skipped(self):
        (self.daybook / "gone.md").symlink_to(self.root / "missing.md")
        s = self.scan()
        self.assertEqual((s.items, s.errors), ([], []))

    def test_future_date_in_file_name_and_no_line_is_a_warning(self):
        future = self.memo("2026-12-04-later.md", "No line\n")
        self.memo("2026-12-05-open.md", "Remind: 2026-12-05 Later\n")
        self.memo("2026-12-05-closed.md", "Reminded: 2026-12-05 Later\n")
        self.memo("2026-12-03-today.md", "No line\n")
        self.memo("notes.md", "No line\n")
        s = self.scan()
        self.assertEqual(len(s.warnings), 1)
        self.assertTrue(str(s.warnings[0]).startswith(f"{future} "))


class ZibaTest(Fixture):
    def card(self, name, *fields):
        path = self.actions / name
        path.write_text("---\ntype: Action\n" + "".join(f + "\n" for f in fields) + "---\ndue: 2020-01-01\n", "utf-8")
        return path

    def test_reads_only_open_cards_with_a_date(self):
        open_card = self.card("open.md", 'title: "Ping someone"', "state: next", "due: 2026-11-26")
        self.card("done.md", "title: Done", "state: done", "due: 2026-11-26")
        self.card("dropped.md", "title: Dropped", "state: dropped", "due: 2026-11-26")
        wrong = self.card("wrong.md", "title: Wrong", "state: waiting", "due: 2026-13-01")
        self.card("nodue.md", "title: No due", "state: doing")
        s = self.scan()
        self.assertEqual(s.items, [dr.Item(datetime(2026, 11, 26, 9, 0), "Ping someone", open_card)])
        self.assertEqual(len(s.errors), 1)
        self.assertTrue(str(s.errors[0]).startswith(f"{wrong} "))

    def test_missing_directory_is_not_an_error(self):
        self.actions.rmdir()
        s = self.scan()
        self.assertEqual((s.items, s.errors), ([], []))


class GroupTest(unittest.TestCase):
    def test_due_now_due_in_one_minute_and_due_yesterday(self):
        due = dr.Item(NOW, "now", Path("/m.md"))
        later = dr.Item(NOW + timedelta(minutes=1), "later", Path("/m.md"))
        old = dr.Item(NOW - timedelta(days=1), "yesterday", Path("/m.md"))
        self.assertEqual(dr.groups([later, due, old], NOW), {"Overdue": [old], "Due": [due], "Next": [later]})

    def test_local_time_on_the_summer_time_change(self):
        # Finland moves the clock from 03:00 to 04:00 on 2027-03-28, so 09:00 is 06:00 UTC.
        self.addCleanup(time.tzset)
        with mock.patch.dict(os.environ, {"TZ": "Europe/Helsinki"}):
            time.tzset()
            nine = dr.Item(datetime(2027, 3, 28, 9, 0), "nine", Path("/m.md"))
            local = lambda utc: datetime.fromtimestamp(datetime.fromisoformat(utc).timestamp())
            self.assertEqual(dr.groups([nine], local("2027-03-28T06:00+00:00"))["Due"], [nine])
            self.assertEqual(dr.groups([nine], local("2027-03-28T05:59+00:00"))["Next"], [nine])


class NotifyTest(Fixture):
    def setUp(self):
        super().setUp()
        self.log = self.root / "calls.jsonl"
        self.fake = self.root / "notify-send"
        self.fake_exit(0)

    def fake_exit(self, code, sleep=0):
        self.fake.write_text(
            "#!/usr/bin/python3\nimport json, sys, time\n"
            f"time.sleep({sleep})\n"
            f"with open({str(self.log)!r}, 'a') as f: f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            f"sys.exit({code})\n"
        )
        self.fake.chmod(0o755)

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def shown(self):
        db = self.state / "torni.db"
        if not db.exists():
            return []
        with closing(sqlite3.connect(db)) as con:
            return con.execute("SELECT time, shown FROM shown").fetchall()

    def notify(self, now=NOW, session=True):
        return dr.notify(self.scan(now.date()), now, self.state, str(self.fake), lambda: session)

    def test_second_run_on_the_same_day_shows_nothing(self):
        self.memo("memo.md", "Remind: 2026-12-03 09:00 Once\n")
        self.assertEqual(self.notify(), 0)
        self.assertEqual(self.notify(NOW + timedelta(minutes=15)), 0)
        self.assertEqual(len(self.calls()), 1)

    def test_next_day_shows_again(self):
        self.memo("memo.md", "Remind: 2026-12-03 09:00 Daily\n")
        self.notify()
        self.notify(NOW + timedelta(days=1))
        self.assertEqual(len(self.calls()), 2)

    def test_postponed_line_shows_at_the_new_time(self):
        path = self.memo("memo.md", "Remind: 2026-12-03 09:00 Move me\n")
        self.notify()
        path.write_text("Remind: 2026-12-03 14:00 Move me\n")
        self.notify(NOW.replace(hour=13))
        self.notify(NOW.replace(hour=14))
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.shown(), [("14:00", "2026-12-03")])

    def test_failed_notify_send_writes_no_state_and_next_run_tries_again(self):
        self.memo("memo.md", "Remind: 2026-12-03 Retry\n")
        self.fake_exit(1)
        self.assertEqual(self.notify(), 1)
        self.assertEqual(self.shown(), [])
        self.fake_exit(0)
        self.assertEqual(self.notify(), 0)
        self.assertEqual(len(self.calls()), 2)

    def test_notify_send_that_hangs_is_a_failure(self):
        self.memo("memo.md", "Remind: 2026-12-03 Hang\n")
        self.fake_exit(0, sleep=5)
        with mock.patch.object(dr, "NOTIFY_TIMEOUT", 0.2):
            self.assertEqual(self.notify(), 1)
        self.assertEqual(self.shown(), [])

    def test_no_graphical_session_shows_nothing_and_writes_no_state(self):
        self.memo("memo.md", "Remind: 2026-12-03 Hidden\n")
        self.assertEqual(self.notify(session=False), 0)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.state.exists())

    def test_damaged_state_starts_empty(self):
        self.memo("memo.md", "Remind: 2026-12-03 Again\n")
        self.state.mkdir()
        (self.state / "torni.db").write_bytes(b"not a database " * 100)
        self.assertEqual(self.notify(), 0)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.shown(), [("09:00", "2026-12-03")])

    def test_seven_items_show_five_and_the_number_of_the_others(self):
        self.memo("memo.md", "".join(f"Remind: 2026-12-03 Item {n}\n" for n in range(7)))
        self.notify()
        body = self.calls()[0][-1]
        self.assertEqual([n for n in range(7) if f"Item {n}" in body], [0, 1, 2, 3, 4])
        self.assertTrue(body.endswith("2 more"))

    def test_text_goes_to_notify_send_as_data(self):
        text = f"-x <b> & \"q\" 'q' $(touch {self.root}/pwned)"
        path = self.memo("memo.md", f"Remind: 2026-12-03 {text}\n")
        self.notify()
        escaped = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        self.assertEqual(self.calls(), [[
            "-u", "critical", "-a", "torni", "-h", "string:desktop-entry:pet.repo.torni", "--", "Torni: 1 reminder",
            f"2026-12-03 09:00 {escaped}\n{path}",
        ]])
        self.assertFalse((self.root / "pwned").exists())


class JsonTest(Fixture):
    def test_list_json_has_what_the_ui_needs(self):
        memo = self.memo("memo.md", "# T\n- Remind: 2026-12-02 Old\nRemind: 2026-12-03 10:00 Later\nRemind: 2026-02-30 Wrong\n")
        card = self.actions / "card.md"
        card.write_text("---\ntitle: Card\nstate: next\ndue: 2026-12-03\n---\n")
        data = json.loads(json.dumps(dr.to_json(self.scan(), NOW)))
        self.assertEqual(data["items"], [
            {"group": "Overdue", "date": "2026-12-02", "time": "09:00", "text": "Old",
             "path": str(memo), "line": 2, "raw": "- Remind: 2026-12-02 Old"},
            {"group": "Due", "date": "2026-12-03", "time": "09:00", "text": "Card",
             "path": str(card), "line": None, "raw": None},
            {"group": "Next", "date": "2026-12-03", "time": "10:00", "text": "Later",
             "path": str(memo), "line": 3, "raw": "Remind: 2026-12-03 10:00 Later"},
        ])
        self.assertEqual([(e["path"], e["line"]) for e in data["errors"]], [(str(memo), 4)])
        self.assertEqual(data["warnings"], [])


class EditTest(Fixture):
    def test_done_closes_the_line_and_keeps_the_rest_of_the_file(self):
        path = self.memo("memo.md", "# T\r\n- Remind: 2026-12-03 Close me\r\nEnd\r\n")
        dr.done(path, 2, "- Remind: 2026-12-03 Close me")
        self.assertEqual(path.read_bytes(), b"# T\r\n- Reminded: 2026-12-03 Close me\r\nEnd\r\n")

    def test_postpone_changes_the_date_and_keeps_the_time_and_the_text(self):
        path = self.memo("memo.md", "Remind: 2026-12-03 14:30 Later\n")
        dr.postpone(path, 1, "Remind: 2026-12-03 14:30 Later", "2026-12-07")
        self.assertEqual(path.read_text(), "Remind: 2026-12-07 14:30 Later\n")

    def test_line_that_changed_is_not_edited(self):
        text = "# Title\nRemind: 2026-12-03 Edited by hand\n"
        path = self.memo("memo.md", text)
        line = "Remind: 2026-12-03 Edited by hand"
        edits = [
            lambda: dr.done(path, 2, "Remind: 2026-12-03 Old text"),
            lambda: dr.postpone(path, 9, line, "2026-12-07"),
            lambda: dr.postpone(path, 2, line, "2026-13-01"),
            lambda: dr.done(path, 1, "# Title"),
        ]
        for edit in edits:
            with self.assertRaises(ValueError):
                edit()
        self.assertEqual(path.read_text(), text)


class OrderTest(Fixture):
    def test_saved_order_controls_group_order_and_puts_new_items_after(self):
        memo = self.memo("memo.md", (
            "Remind: 2026-12-01 First\n"
            "Remind: 2026-12-02 Second\n"
            "Remind: 2026-12-02 10:00 Third\n"
            "Remind: 2026-12-05 Next A\n"
            "Remind: 2026-12-06 Next B\n"
        ))
        items = self.scan().items
        # Put Third before First, leave Second unranked, and reverse Next items.
        keys = [items[2].key(), items[0].key(), items[4].key(), items[3].key()]
        dr.save_order(self.state, keys)
        order = dr.read_order(self.state)
        grouped = dr.groups(items, NOW, order)
        self.assertEqual([i.text for i in grouped["Overdue"]], ["Third", "First", "Second"])
        self.assertEqual([i.text for i in grouped["Next"]], ["Next B", "Next A"])
        data = dr.to_json(self.scan(), NOW, order)
        self.assertEqual([i["text"] for i in data["items"]], ["Third", "First", "Second", "Next B", "Next A"])
        self.assertTrue((self.state / "torni.db").exists())

    def test_read_order_without_db_or_table_returns_empty_and_creates_nothing(self):
        self.assertEqual(dr.read_order(self.state), {})
        self.assertFalse(self.state.exists())
        # An older database that has only the `shown` table still returns empty.
        self.state.mkdir()
        with closing(sqlite3.connect(self.state / "torni.db")) as db:
            db.execute("CREATE TABLE shown (path TEXT, date TEXT, time TEXT, text TEXT, shown TEXT NOT NULL)")
        self.assertEqual(dr.read_order(self.state), {})

    def test_read_order_with_damaged_db_returns_empty(self):
        self.state.mkdir()
        (self.state / "torni.db").write_bytes(b"corrupt " * 100)
        self.assertEqual(dr.read_order(self.state), {})

    def test_parse_order_json_validates_entries(self):
        raw = json.dumps([{"path": "/a.md", "date": "2026-12-03", "time": "09:00", "text": "Task"}])
        self.assertEqual(dr.parse_order_json(raw), [("/a.md", "2026-12-03", "09:00", "Task")])
        for bad in ("{}", "[1]", '[{"path": "/a.md"}]', "not json"):
            with self.assertRaises(ValueError):
                dr.parse_order_json(bad)


if __name__ == "__main__":
    unittest.main()
