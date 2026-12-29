import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import torni as dr

TODAY = date(2026, 12, 3)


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

    def card(self, name, *fields):
        path = self.actions / name
        path.write_text("---\ntype: Action\n" + "".join(f + "\n" for f in fields) + "---\ndue: 2020-01-01\n", "utf-8")
        return path

    def scan(self, today=TODAY):
        return dr.scan(self.daybook, self.actions, today)


class LineTest(Fixture):
    def test_reads_line_with_and_without_time_and_with_dash(self):
        path = self.memo("a/memo.md", "Remind: 2026-12-03 13:30 With time\n- Remind: 2026-12-04 No time\n")
        s = self.scan()
        self.assertEqual(s.errors, [])
        self.assertEqual([(i.when, i.text, i.path) for i in s.items], [
            (date(2026, 12, 3), "With time", path),
            (date(2026, 12, 4), "No time", path),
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
        self.assertEqual([(i.when, i.text, i.path) for i in s.items], [(date(2026, 12, 3), "After the fences", path)])

    def test_reminded_dropped_and_done_are_not_items(self):
        self.memo("memo.md", (
            "Reminded: 2026-12-03 Closed\n"
            "Dropped: 2026-12-03 Not doing\n"
            "- Dropped: 2026-12-03 Bullet not doing\n"
            "Done: 2026-12-03 Other use\n"
        ))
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
        self.memo("2026-12-05-dropped.md", "Dropped: 2026-12-05 Later\n")
        self.memo("2026-12-03-today.md", "No line\n")
        self.memo("notes.md", "No line\n")
        s = self.scan()
        self.assertEqual(len(s.warnings), 1)
        self.assertTrue(str(s.warnings[0]).startswith(f"{future} "))


class ZibaTest(Fixture):
    def test_reads_open_cards_with_and_without_due_date(self):
        dated = self.card("open.md", 'title: "Ping someone"', "state: next", "due: 2026-11-26")
        undated_next = self.card("nodue-next.md", "title: Do thing", "state: next", "priority: high")
        undated_wait = self.card("nodue-wait.md", "title: Wait for reply", "state: waiting")
        self.card("done.md", "title: Done", "state: done", "due: 2026-11-26")
        self.card("dropped.md", "title: Dropped", "state: dropped", "due: 2026-11-26")
        wrong = self.card("wrong.md", "title: Wrong", "state: waiting", "due: 2026-13-01")
        s = self.scan()
        self.assertEqual(
            [(i.when, i.text, i.path, i.state) for i in s.items],
            [
                (date(2026, 11, 26), "Ping someone", dated, "next"),
                (None, "Do thing", undated_next, "next"),
                (None, "Wait for reply", undated_wait, "waiting"),
            ],
        )
        self.assertEqual(len(s.errors), 1)
        self.assertTrue(str(s.errors[0]).startswith(f"{wrong} "))

    def test_missing_directory_is_not_an_error(self):
        self.actions.rmdir()
        s = self.scan()
        self.assertEqual((s.items, s.errors), ([], []))

    def test_set_due_updates_inserts_and_clears_frontmatter(self):
        card = self.card("task.md", "title: Task", "state: next", "priority: normal")
        dr.set_due(card, "2026-12-20")
        self.assertIn("due: 2026-12-20\n", card.read_text())
        dr.set_due(card, "2027-01-05")
        content = card.read_text()
        self.assertIn("due: 2027-01-05\n", content)
        self.assertNotIn("2026-12-20", content)
        # Body text after --- stays intact.
        self.assertTrue(content.endswith("---\ndue: 2020-01-01\n"))
        dr.set_due(card, "")
        fm = dr.front_matter(card.read_text())
        self.assertNotIn("due", fm)
        self.assertTrue(card.read_text().endswith("---\ndue: 2020-01-01\n"))

    def test_set_due_rejects_invalid_date(self):
        card = self.card("task.md", "title: Task", "state: next")
        with self.assertRaises(ValueError):
            dr.set_due(card, "2026-02-30")

    def test_done_card_invokes_kb_action_set_as_owner(self):
        kb_root = self.root / "kb"
        (kb_root / ".kb.json").write_text(json.dumps({"owner": "prepo"}))
        tools = kb_root / "tools/kb"
        tools.mkdir(parents=True)
        log = self.root / "kb_call.json"
        (tools / "__init__.py").write_text("")
        (tools / "__main__.py").write_text(
            "import json, sys\n"
            f"open({str(log)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        )
        card = self.card("sample.md", "title: Sample", "state: next")
        dr.done_card(card, kb_root=kb_root)
        self.assertEqual(
            json.loads(log.read_text()),
            ["--root", str(kb_root), "action", "set", "/wiki/actions/sample.md", "done", "--by", "human:prepo"],
        )

    def test_done_card_refuses_file_outside_actions(self):
        memo = self.memo("outside.md", "Remind: 2026-12-03 Outside\n")
        with self.assertRaises(ValueError):
            dr.done_card(memo, kb_root=self.root / "kb")

    def test_drop_card_invokes_kb_action_set_dropped_as_owner(self):
        kb_root = self.root / "kb"
        (kb_root / ".kb.json").write_text(json.dumps({"owner": "prepo"}))
        tools = kb_root / "tools/kb"
        tools.mkdir(parents=True)
        log = self.root / "kb_call.json"
        (tools / "__init__.py").write_text("")
        (tools / "__main__.py").write_text(
            "import json, sys\n"
            f"open({str(log)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        )
        card = self.card("sample.md", "title: Sample", "state: next")
        dr.drop_card(card, kb_root=kb_root)
        self.assertEqual(
            json.loads(log.read_text()),
            ["--root", str(kb_root), "action", "set", "/wiki/actions/sample.md", "dropped", "--by", "human:prepo"],
        )

    def test_drop_card_refuses_file_outside_actions(self):
        memo = self.memo("outside.md", "Remind: 2026-12-03 Outside\n")
        with self.assertRaises(ValueError):
            dr.drop_card(memo, kb_root=self.root / "kb")

    def test_set_card_state_invokes_kb_action_set_and_rejects_unknown_state(self):
        kb_root = self.root / "kb"
        (kb_root / ".kb.json").write_text(json.dumps({"owner": "prepo"}))
        tools = kb_root / "tools/kb"
        tools.mkdir(parents=True)
        log = self.root / "kb_call.json"
        (tools / "__init__.py").write_text("")
        (tools / "__main__.py").write_text(
            "import json, sys\n"
            f"open({str(log)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        )
        card = self.card("sample.md", "title: Sample", "state: next")
        dr.set_card_state(card, "waiting", kb_root=kb_root)
        self.assertEqual(
            json.loads(log.read_text()),
            ["--root", str(kb_root), "action", "set", "/wiki/actions/sample.md", "waiting", "--by", "human:prepo"],
        )
        with self.assertRaises(ValueError):
            dr.set_card_state(card, "bogus", kb_root=kb_root)


class GroupTest(unittest.TestCase):
    def test_groups_route_dated_undated_waiting_and_now(self):
        old = dr.Item(TODAY - timedelta(days=1), "yesterday", Path("/m.md"), line=1, raw="Remind: 2026-12-02 yesterday")
        due = dr.Item(TODAY, "today", Path("/m.md"), line=2, raw="Remind: 2026-12-03 today")
        later = dr.Item(TODAY + timedelta(days=1), "tomorrow", Path("/m.md"), line=3, raw="Remind: 2026-12-04 tomorrow")
        backlog = dr.Item(None, "no date", Path("/c.md"), state="next")
        dated_wait = dr.Item(TODAY, "wait dated", Path("/w1.md"), state="waiting")
        undated_blocked = dr.Item(None, "blocked", Path("/w2.md"), state="blocked")
        grouped = dr.groups([later, backlog, due, old, dated_wait, undated_blocked])
        self.assertEqual(list(grouped), ["Now", "Next", "Waiting", "Backlog"])
        self.assertEqual(
            grouped,
            {
                "Now": [],
                "Next": [old, due, later],
                "Waiting": [dated_wait, undated_blocked],
                "Backlog": [backlog],
            },
        )
        layout = {
            later.layout_key(): ("Now", 0),
            backlog.layout_key(): ("Now", 1),
            old.layout_key(): ("Next", 2),
            due.layout_key(): ("Waiting", 3),
            dated_wait.layout_key(): ("Now", 4),
        }
        self.assertEqual(
            dr.groups([later, backlog, due, old, dated_wait, undated_blocked], layout),
            {
                "Now": [later, backlog],
                "Next": [old],
                "Waiting": [due, dated_wait, undated_blocked],
                "Backlog": [],
            },
        )

    def test_ziba_card_leaves_waiting_when_state_becomes_next(self):
        dated = dr.Item(TODAY, "dated", Path("/c1.md"), state="next")
        undated = dr.Item(None, "undated", Path("/c2.md"), state="next")
        layout = {
            dated.layout_key(): ("Waiting", 0),
            undated.layout_key(): ("Waiting", 1),
        }
        self.assertEqual(
            dr.groups([dated, undated], layout),
            {"Now": [], "Next": [dated], "Waiting": [], "Backlog": [undated]},
        )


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
            return con.execute("SELECT date, shown FROM shown").fetchall()

    def notify(self, today=TODAY, session=True):
        return dr.notify(self.scan(today), today, self.state, str(self.fake), lambda: session)

    def test_second_run_on_the_same_day_shows_nothing(self):
        self.memo("memo.md", "Remind: 2026-12-03 Once\n")
        self.assertEqual(self.notify(), 0)
        self.assertEqual(self.notify(), 0)
        self.assertEqual(len(self.calls()), 1)

    def test_next_day_shows_again(self):
        self.memo("memo.md", "Remind: 2026-12-03 Daily\n")
        self.notify()
        self.notify(TODAY + timedelta(days=1))
        self.assertEqual(len(self.calls()), 2)

    def test_backlog_cards_never_trigger_notifications(self):
        self.card("nodue.md", "title: Undated", "state: next")
        self.assertEqual(self.notify(), 0)
        self.assertEqual(self.calls(), [])

    def test_waiting_items_never_trigger_notifications(self):
        self.card("wait.md", "title: Wait dated", "state: waiting", "due: 2026-12-01")
        self.card("blocked.md", "title: Blocked dated", "state: blocked", "due: 2026-12-03")
        memo = self.memo("memo.md", "Remind: 2026-12-03 Daybook waiting\n")
        dr.save_layout(self.state, [(str(memo), "Daybook waiting", "Waiting")])
        self.assertEqual(self.notify(), 0)
        self.assertEqual(self.calls(), [])
        dr.save_layout(self.state, [(str(memo), "Daybook waiting", "Next")])
        self.assertEqual(self.notify(), 0)
        self.assertEqual(len(self.calls()), 1)

    def test_postponed_line_shows_on_the_new_date(self):
        path = self.memo("memo.md", "Remind: 2026-12-03 Move me\n")
        self.notify()
        path.write_text("Remind: 2026-12-04 Move me\n")
        self.notify(TODAY)
        self.assertEqual(len(self.calls()), 1)
        self.notify(TODAY + timedelta(days=1))
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.shown(), [("2026-12-04", "2026-12-04")])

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
        self.assertEqual(self.shown(), [("2026-12-03", "2026-12-03")])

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
            f"2026-12-03 {escaped}\n{path}",
        ]])
        self.assertFalse((self.root / "pwned").exists())


class JsonTest(Fixture):
    def test_list_json_has_what_the_ui_needs(self):
        memo = self.memo("memo.md", "# T\n- Remind: 2026-12-02 Old\nRemind: 2026-12-04 Later\nRemind: 2026-02-30 Wrong\n")
        dated_card = self.card("dated.md", "title: Card", "state: next", "due: 2026-12-03")
        waiting_dated = self.card("wait-dated.md", "title: Waiting dated", "state: waiting", "due: 2026-12-01")
        waiting_card = self.card("wait.md", "title: Undated wait", "state: waiting")
        backlog_card = self.card("backlog.md", "title: Undated", "state: next")
        data = json.loads(json.dumps(dr.to_json(self.scan(), TODAY)))
        self.assertEqual(data["items"], [
            {
                "group": "Next", "date": "2026-12-02", "overdue": True, "due": True,
                "source": "daybook", "state": None, "text": "Old",
                "path": str(memo), "line": 2, "raw": "- Remind: 2026-12-02 Old",
            },
            {
                "group": "Next", "date": "2026-12-03", "overdue": False, "due": True,
                "source": "ziba", "state": "next", "text": "Card",
                "path": str(dated_card), "line": None, "raw": None,
            },
            {
                "group": "Next", "date": "2026-12-04", "overdue": False, "due": False,
                "source": "daybook", "state": None, "text": "Later",
                "path": str(memo), "line": 3, "raw": "Remind: 2026-12-04 Later",
            },
            {
                "group": "Waiting", "date": "2026-12-01", "overdue": True, "due": False,
                "source": "ziba", "state": "waiting", "text": "Waiting dated",
                "path": str(waiting_dated), "line": None, "raw": None,
            },
            {
                "group": "Waiting", "date": None, "overdue": False, "due": False,
                "source": "ziba", "state": "waiting", "text": "Undated wait",
                "path": str(waiting_card), "line": None, "raw": None,
            },
            {
                "group": "Backlog", "date": None, "overdue": False, "due": False,
                "source": "ziba", "state": "next", "text": "Undated",
                "path": str(backlog_card), "line": None, "raw": None,
            },
        ])
        self.assertEqual([(e["path"], e["line"]) for e in data["errors"]], [(str(memo), 4)])
        self.assertEqual(data["warnings"], [])


class EditTest(Fixture):
    def test_done_closes_the_line_and_keeps_the_rest_of_the_file(self):
        path = self.memo("memo.md", "# T\r\n- Remind: 2026-12-03 Close me\r\nEnd\r\n")
        dr.done(path, 2, "- Remind: 2026-12-03 Close me")
        self.assertEqual(path.read_bytes(), b"# T\r\n- Reminded: 2026-12-03 Close me\r\nEnd\r\n")

    def test_drop_marks_line_dropped_and_keeps_the_rest_of_the_file(self):
        path = self.memo("memo.md", "# T\r\n- Remind: 2026-12-03 Drop me\r\nEnd\r\n")
        dr.drop(path, 2, "- Remind: 2026-12-03 Drop me")
        self.assertEqual(path.read_bytes(), b"# T\r\n- Dropped: 2026-12-03 Drop me\r\nEnd\r\n")
        s = self.scan()
        self.assertEqual((s.items, s.errors), ([], []))

    def test_postpone_changes_the_date_and_drops_the_time(self):
        path = self.memo("memo.md", "Remind: 2026-12-03 14:30 Later\n")
        dr.postpone(path, 1, "Remind: 2026-12-03 14:30 Later", "2026-12-07")
        self.assertEqual(path.read_text(), "Remind: 2026-12-07 Later\n")

    def test_line_that_changed_is_not_edited(self):
        text = "# Title\nRemind: 2026-12-03 Edited by hand\n"
        path = self.memo("memo.md", text)
        line = "Remind: 2026-12-03 Edited by hand"
        edits = [
            lambda: dr.done(path, 2, "Remind: 2026-12-03 Old text"),
            lambda: dr.drop(path, 2, "Remind: 2026-12-03 Old text"),
            lambda: dr.drop(path, 1, "# Title"),
            lambda: dr.postpone(path, 9, line, "2026-12-07"),
            lambda: dr.postpone(path, 2, line, "2026-13-01"),
            lambda: dr.done(path, 1, "# Title"),
        ]
        for edit in edits:
            with self.assertRaises(ValueError):
                edit()
        self.assertEqual(path.read_text(), text)

    def test_cli_drop_dispatches_daybook_ziba_and_rejects_missing_raw(self):
        memo = self.memo("memo.md", "Remind: 2026-12-03 Drop via cli\n")
        with mock.patch("sys.argv", ["torni", "drop", str(memo), "1", "Remind: 2026-12-03 Drop via cli"]):
            self.assertEqual(dr.main(), 0)
        self.assertEqual(memo.read_text(), "Dropped: 2026-12-03 Drop via cli\n")

        card = self.card("sample.md", "title: Sample", "state: next")
        with mock.patch.object(dr, "drop_card") as fake_drop_card:
            with mock.patch("sys.argv", ["torni", "drop", str(card)]):
                self.assertEqual(dr.main(), 0)
            fake_drop_card.assert_called_once_with(card)

        with mock.patch("sys.argv", ["torni", "drop", str(memo), "1"]), redirect_stderr(io.StringIO()):
            self.assertEqual(dr.main(), 1)

    def test_cli_set_state_dispatches_to_set_card_state(self):
        card = self.card("sample.md", "title: Sample", "state: next")
        with mock.patch.object(dr, "set_card_state") as fake_set_state:
            with mock.patch("sys.argv", ["torni", "set-state", str(card), "waiting"]):
                self.assertEqual(dr.main(), 0)
            fake_set_state.assert_called_once_with(card, "waiting")


class LayoutTest(Fixture):
    def test_saved_layout_controls_now_membership_and_order_across_date_edits(self):
        memo = self.memo("memo.md", (
            "Remind: 2026-12-01 First\n"
            "Remind: 2026-12-02 Second\n"
            "Remind: 2026-12-05 Third\n"
        ))
        items = self.scan().items
        entries = [
            (str(memo), "Third", "Now"),
            (str(memo), "Second", "Next"),
            (str(memo), "First", "Next"),
        ]
        dr.save_layout(self.state, entries)
        layout = dr.read_layout(self.state)
        grouped = dr.groups(items, layout)
        self.assertEqual([i.text for i in grouped["Now"]], ["Third"])
        self.assertEqual([i.text for i in grouped["Next"]], ["Second", "First"])
        # Changing the date of an item in Now keeps it in Now.
        dr.postpone(memo, 3, "Remind: 2026-12-05 Third", "2026-12-20")
        grouped_after = dr.groups(self.scan().items, dr.read_layout(self.state))
        self.assertEqual([(i.text, i.when) for i in grouped_after["Now"]], [("Third", date(2026, 12, 20))])

    def test_read_layout_migrates_old_item_order_and_handles_missing_or_damaged_db(self):
        self.assertEqual(dr.read_layout(self.state), {})
        self.assertFalse(self.state.exists())
        self.state.mkdir()
        with closing(sqlite3.connect(self.state / "torni.db")) as db:
            db.execute("CREATE TABLE item_order (path TEXT, date TEXT, time TEXT, text TEXT, position INTEGER NOT NULL)")
            db.execute("INSERT INTO item_order VALUES ('/a.md', '2026-12-03', '09:00', 'Task', 2)")
            db.commit()
        self.assertEqual(dr.read_layout(self.state), {("/a.md", "Task"): ("", 2)})
        (self.state / "torni.db").write_bytes(b"corrupt " * 100)
        self.assertEqual(dr.read_layout(self.state), {})

    def test_parse_layout_json_validates_entries(self):
        raw = json.dumps([
            {"path": "/a.md", "text": "Task", "group": "Now"},
            {"path": "/w.md", "text": "Blocked", "group": "Waiting"},
            {"path": "/b.md", "text": "Other"},
        ])
        self.assertEqual(
            dr.parse_layout_json(raw),
            [("/a.md", "Task", "Now"), ("/w.md", "Blocked", "Waiting"), ("/b.md", "Other", "")],
        )
        for bad in ("{}", "[1]", '[{"path": "/a.md"}]', '[{"path": "/a.md", "text": "x", "group": "Bogus"}]', "not json"):
            with self.assertRaises(ValueError):
                dr.parse_layout_json(bad)


if __name__ == "__main__":
    unittest.main()
