import json
import sqlite3
import unittest
from unittest.mock import patch

import ledger


class SessionClassificationIndexTest(unittest.TestCase):
    now = 50 * 86400

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(ledger.SCHEMA)
        ledger.migrate_links(self.conn)
        for name, value in (("codex_extras", ({}, {})), ("codex_threads", {}), ("claude_live", {}), ("claude_bangs", {})):
            mock = patch.object(ledger, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        self.topic = ledger.ensure_topic(self.conn, "Library", "Sample", self.now)

    def add_session(self, sid, age_days, topic_id=None, done=False):
        key = "claude:" + sid
        last = self.now - age_days * 86400
        state = ledger.new_state("claude", sid, "")
        state.update(custom_title=sid, cwd="/tmp/example", n_prompts=1, last_ts=last)
        self.conn.execute("INSERT INTO sessions VALUES (?,?,?)", (key, last, json.dumps(state)))
        if topic_id is not None:
            self.conn.execute("INSERT INTO session_topics VALUES (?,?,?)", (key, topic_id, last))
        if done:
            self.conn.execute("INSERT INTO overrides VALUES (?, 'done', NULL, ?)", (key, last))
        return key

    def test_saved_topic_survives_both_queue_windows_without_returning_to_queue(self):
        active = self.add_session("active", 1, self.topic)
        done = self.add_session("done", 1, self.topic, done=True)
        older = self.add_session("older", 40, self.topic, done=True)
        self.add_session("other", 40)

        board = ledger.build_board(self.conn, ledger.DEFAULTS, self.now)
        self.assertEqual([it["key"] for g in board["groups"] for it in g["items"]], [active])
        self.assertEqual([it["key"] for it in board["hidden"]], [done])
        self.assertEqual([it["key"] for it in board["classifiedHistory"]], [older])
        ref = board["classifiedHistory"][0]
        detail = ledger.history_task_detail(self.conn, ledger.DEFAULTS, older, self.now)
        self.assertEqual(ref["topic"], {"id": self.topic, "name": "Sample", "project": "Library"})
        self.assertEqual((ref["title"], ref["topic"], ref["last"]), (detail["title"], detail["topic"], detail["last"]))
        self.assertTrue(detail["historical"])

    def test_manual_project_with_no_topic_survives_the_active_window(self):
        key = self.add_session("moved", 20)
        ledger.meta_set(self.conn, "moved", json.dumps({key: "Library"}))
        self.conn.execute("INSERT INTO session_topics VALUES (?, NULL, ?)", (key, self.now))

        board = ledger.build_board(self.conn, ledger.DEFAULTS, self.now)
        self.assertFalse(any(g["items"] for g in board["groups"]))
        self.assertFalse(board["hidden"])
        self.assertEqual([(it["key"], it["projectKey"], it["topic"]) for it in board["classifiedHistory"]],
                         [(key, "Library", None)])
