import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import daybook_remind as dr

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
        self.assertEqual([e.split(" ")[0] for e in s.errors], [f"{path}:{n}" for n in (2, 3, 4, 5)])


class FileTest(Fixture):
    def test_file_that_is_not_utf8_is_an_error(self):
        path = self.daybook / "latin1.md"
        path.write_bytes(b"Remind: 2026-12-03 K\xe4ynti\n")
        s = self.scan()
        self.assertEqual(s.items, [])
        self.assertEqual(len(s.errors), 1)
        self.assertTrue(s.errors[0].startswith(f"{path} "))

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
        self.assertTrue(s.warnings[0].startswith(f"{future} "))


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
        self.assertTrue(s.errors[0].startswith(f"{wrong} "))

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
        entries = json.loads((self.state / "shown.json").read_text())
        self.assertEqual([e["time"] for e in entries], ["14:00"])

    def test_failed_notify_send_writes_no_state_and_next_run_tries_again(self):
        self.memo("memo.md", "Remind: 2026-12-03 Retry\n")
        self.fake_exit(1)
        self.assertEqual(self.notify(), 1)
        self.assertFalse((self.state / "shown.json").exists())
        self.fake_exit(0)
        self.assertEqual(self.notify(), 0)
        self.assertEqual(len(self.calls()), 2)

    def test_notify_send_that_hangs_is_a_failure(self):
        self.memo("memo.md", "Remind: 2026-12-03 Hang\n")
        self.fake_exit(0, sleep=5)
        with mock.patch.object(dr, "NOTIFY_TIMEOUT", 0.2):
            self.assertEqual(self.notify(), 1)
        self.assertFalse((self.state / "shown.json").exists())

    def test_no_graphical_session_shows_nothing_and_writes_no_state(self):
        self.memo("memo.md", "Remind: 2026-12-03 Hidden\n")
        self.assertEqual(self.notify(session=False), 0)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.state.exists())

    def test_damaged_state_starts_empty(self):
        self.memo("memo.md", "Remind: 2026-12-03 Again\n")
        for damage in ("{not json", '{"a": 1}', "[1]"):
            self.state.mkdir(exist_ok=True)
            (self.state / "shown.json").write_text(damage)
            self.assertEqual(self.notify(), 0)
        self.assertEqual(len(self.calls()), 3)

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
            "-u", "critical", "-a", "daybook", "--", "Daybook: 1 reminder",
            f"2026-12-03 09:00 {escaped}\n{path}",
        ]])
        self.assertFalse((self.root / "pwned").exists())


if __name__ == "__main__":
    unittest.main()
