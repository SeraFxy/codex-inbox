import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ledger


class SessionTitleSearchTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        for name, value in (("CODEX_HOME", str(self.home)), ("_threads_cache", {"at": 0, "signature": None, "map": {}}),
                            ("_codex_cache", {"mtime": None, "titles": {}, "goals": {}, "goals_at": 0})):
            change = patch.object(ledger, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(ledger.SCHEMA)
        ledger.migrate_links(self.conn)
        self.sid = "00000000-0000-0000-0000-000000000001"
        self.key = "codex:" + self.sid

    def codex_db(self, has_name=True):
        source = sqlite3.connect(self.home / "state_5.sqlite")
        self.addCleanup(source.close)
        source.execute("PRAGMA journal_mode=WAL")
        source.execute("CREATE TABLE threads (id TEXT, source TEXT, cwd TEXT, title TEXT, updated_at INTEGER"
                       + (", name TEXT" if has_name else "") + ")")
        return source

    def index_title(self, title):
        (self.home / "session_index.jsonl").write_text(json.dumps({"id": self.sid, "thread_name": title}) + "\n")

    def add_prompt(self, key, text, title, ts=10):
        self.conn.execute("INSERT INTO prompts VALUES (?,?,?,?,?,?,?,?)",
                          (key, key, key.split(":")[0], ts, text, "Example", "/tmp/example", title))

    def search(self, query, **options):
        return ledger.search_sessions(self.conn, query, cross=False, handoff=True, **options)

    def test_current_codex_title_ranks_before_newer_references(self):
        source = self.codex_db()
        title = "⭐ IT 审计项目评审"
        source.execute("INSERT INTO threads VALUES (?, 'vscode', '/tmp/example', 'Initial prompt', 10, ?)", (self.sid, title))
        source.commit()
        self.index_title("Previous sidebar name")
        self.add_prompt(self.key, "Review the requirements", "Initial prompt")
        ref = "claude:reference"
        self.add_prompt(ref, "参照 IT审计项目评审的内容", "Planning", ts=20)

        result = self.search("it审计 项目评审", limit=1)
        self.assertEqual((result["total"], result["promptTotal"]), (2, 1))
        match = result["sessions"][0]
        self.assertEqual((match["key"], match["title"], match["titleHit"], match["hits"], match["preview"]),
                         (self.key, title, True, 0, []))
        self.assertEqual(self.search("it审计 项目评审", limit=1, offset=1)["sessions"][0]["key"], ref)
        self.assertEqual(self.search("it审计 项目评审", tool="claude")["total"], 1)
        self.assertEqual(ledger.history_task_detail(self.conn, ledger.DEFAULTS, self.key)["title"], title)

        self.conn.execute("UPDATE prompts SET text=? WHERE session_key=?", ("准备 IT审计 项目评审资料", self.key))
        result = self.search("it审计 项目评审")
        self.assertEqual([item["key"] for item in result["sessions"]], [self.key, ref])
        self.assertEqual(result["sessions"][0]["hits"], 1)
        self.assertEqual(len(result["sessions"][0]["preview"]), 1)

    def test_title_only_codex_session_can_open_detail_and_client(self):
        source = self.codex_db()
        source.executemany("INSERT INTO threads VALUES (?, ?, '/tmp/example', 'Initial prompt', 32, ?)", [
            (self.sid, "vscode", "项目纪要 A_1"),
            ("agent", "mcp", "项目纪要 A_1"),
        ])
        source.commit()
        matches = self.search("a_1")["sessions"]
        self.assertEqual([(r["key"], r["count"], r["lastTs"]) for r in matches], [(self.key, 0, 32)])
        self.assertEqual(self.search("a%1")["total"], 0)
        item = ledger.history_task_detail(self.conn, ledger.DEFAULTS, self.key)
        self.assertEqual((item["title"], item["last"], item["historical"]), ("项目纪要 A_1", 32, True))
        with patch.object(ledger, "run") as run:
            self.assertTrue(ledger.open_session(self.conn, self.key)[0])
            run.assert_called_once_with(["open", "codex://threads/" + self.sid])

    def test_older_state_schema_uses_index_title(self):
        source = self.codex_db(has_name=False)
        source.execute("INSERT INTO threads VALUES (?, 'cli', '/tmp/example', 'Initial prompt', 10)", (self.sid,))
        source.commit()
        self.index_title("手动命名的会议")
        self.assertEqual(self.search("命名的会议")["sessions"][0]["title"], "手动命名的会议")

    def test_name_change_in_wal_updates_title_search(self):
        source = self.codex_db()
        source.execute("INSERT INTO threads VALUES (?, 'vscode', '', 'Initial prompt', 10, 'Before rename')", (self.sid,))
        source.commit()
        self.assertEqual(self.search("Before rename")["total"], 1)
        source.execute("UPDATE threads SET name='After rename'")
        source.commit()
        self.assertEqual(self.search("After rename")["total"], 1)
        self.assertEqual(self.search("Before rename")["total"], 0)

    def test_current_claude_title_is_searchable_without_matching_a_message(self):
        key = "claude:meeting"
        st = ledger.new_state("claude", "meeting", "/tmp/meeting.jsonl")
        st.update(custom_title="季度合同评审", n_prompts=1)
        self.conn.execute("INSERT INTO sessions VALUES (?, ?, ?)", (key, 20, json.dumps(st)))
        self.add_prompt(key, "Review the requirements", "Initial prompt")
        match = self.search("季度 合同")["sessions"][0]
        self.assertEqual((match["key"], match["title"], match["hits"], match["titleHit"]),
                         (key, "季度合同评审", 0, True))
