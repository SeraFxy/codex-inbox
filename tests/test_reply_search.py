import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ledger


CLAUDE_ID = "00000000-0000-0000-0000-000000000001"
CODEX_ID = "00000000-0000-0000-0000-000000000002"


def record(kind, second, **fields):
    return {"type": kind, "timestamp": f"2026-01-01T00:00:{second:02}Z", **fields}


def claude_reply(second, text, stop="end_turn", **fields):
    return record("assistant", second, message={
        "content": [{"type": "text", "text": text}], "stop_reason": stop,
    }, **fields)


class ReplySearchTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name)
        self.claude = home / "projects" / "example" / (CLAUDE_ID + ".jsonl")
        self.codex = home / "sessions" / "2026" / "01" / "01" / ("rollout-" + CODEX_ID + ".jsonl")
        for path in (self.claude, self.codex):
            path.parent.mkdir(parents=True)
        settings = patch.multiple(ledger, CLAUDE_PROJECTS=str(home / "projects"), CODEX_HOME=str(home),
                                  codex_extras=lambda: ({}, {}), codex_threads=lambda: {})
        settings.start()
        self.addCleanup(settings.stop)
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(ledger.SCHEMA)
        ledger.migrate_links(self.conn)

    def write(self, path, *records, mode="a"):
        with path.open(mode, encoding="utf-8") as log:
            for row in records:
                log.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")

    def search(self, query, handoff=True, **kwargs):
        return ledger.search_sessions(self.conn, query, handoff=handoff, cross=False, **kwargs)

    def test_registered_chatgpt_link_shows_its_source_without_counting_as_local_history(self):
        link = "https://example.com/report"
        chat = "https://chatgpt.com/c/" + CODEX_ID
        sources = [
            {"url": link + "/#details", "chat": chat, "title": "Example report",
             "at": "2026-01-01T00:00:00Z"},
            {"url": link, "chat": "https://chatgpt.com.example.com/c/" + CODEX_ID, "title": "Invalid"},
            {"url": "https://[", "chat": chat, "title": "Invalid"},
        ]
        options = {"chatgpt_search_links": sources}

        result = self.search(link, **options)
        self.assertEqual((result["total"], result["promptTotal"], result["outputHits"]), (1, 0, 0))
        session, = result["sessions"]
        self.assertEqual((session["key"], session["title"], session["matchedUrl"]),
                         ("chatgpt:" + CODEX_ID, "Example report", link + "/#details"))
        self.assertEqual(self.search(link + "/#other", **options)["total"], 1)
        self.assertEqual(self.search(link + "-other", **options)["total"], 0)
        self.assertEqual(self.search(link, offset=1, **options)["sessions"], [])
        self.assertEqual(self.search(link, handoff=False, **options)["total"], 0)
        self.assertEqual(self.search(link, tool="codex", **options)["total"], 0)

    def test_reply_only_result_uses_the_history_message_and_does_not_count_as_a_prompt(self):
        term = "example_study_list"
        self.write(self.claude, record("custom-title", 0, customTitle="Example discussion"),
                   claude_reply(1, "背景" * 130 + "\n用 `" + term + "` 看示例。"),
                   record("user", 2, message={"content": "Follow up"}),
                   claude_reply(3, "关键词 exampleXstudyYlist 不应该命中。"),
                   claude_reply(4, term + " 的后台文本", isSidechain=True))
        ledger.sync_reply_index(self.conn)

        result = self.search(term.upper())
        self.assertEqual((result["total"], result["promptTotal"]), (1, 0))
        session, = result["sessions"]
        self.assertEqual((session["key"], session["title"], session["hits"], session["preview"]),
                         ("claude:" + CLAUDE_ID, "Example discussion", 0, []))
        reply, = session["notes"]
        self.assertEqual(reply["kind"], "reply")
        self.assertIn(term, reply["text"])
        messages, _ = ledger.transcript_history("claude", [str(self.claude)])
        self.assertEqual(reply["messageId"], ledger.history_id("it", messages[0]["ts"], messages[0]["text"]))
        detail = ledger.history_task_detail(self.conn, ledger.DEFAULTS, session["key"])
        self.assertEqual((detail["title"], detail["last"]), (session["title"], messages[-1]["ts"]))
        self.assertEqual(self.search(term, handoff=False)["total"], 0)
        self.assertEqual(self.search(term, tool="codex")["total"], 0)

    def test_append_resumes_a_pending_turn_and_reads_only_complete_lines(self):
        self.write(self.claude, claude_reply(1, "压缩前的回复", stop=None))
        ledger.sync_reply_index(self.conn)
        self.assertEqual(self.search("压缩前")["total"], 0)

        with self.claude.open("a", encoding="utf-8") as log:
            log.write(json.dumps(record("system", 2, subtype="compact_boundary"), separators=(",", ":")))
        ledger.sync_reply_index(self.conn)
        self.assertEqual(self.search("压缩前")["total"], 0)
        with self.claude.open("a") as log:
            log.write("\n")
        ledger.sync_reply_index(self.conn)
        ledger.sync_reply_index(self.conn)
        self.assertEqual(len(self.search("压缩前")["sessions"][0]["notes"]), 1)

    def test_codex_turn_is_indexed_and_a_replaced_or_missing_log_drops_old_hits(self):
        meta = record("session_meta", 0, payload={"id": CODEX_ID, "thread_source": "user", "source": "vscode"})
        self.write(self.codex, meta, record("event_msg", 3, payload={
            "type": "task_complete", "last_agent_message": "See example report number 57.",
        }))
        ledger.sync_reply_index(self.conn)
        self.assertEqual(self.search("report 57", tool="codex")["sessions"][0]["key"], "codex:" + CODEX_ID)

        self.write(self.codex, meta, record("event_msg", 4, payload={
            "type": "task_complete", "last_agent_message": "The revised example report number is 86.",
        }), mode="w")
        ledger.sync_reply_index(self.conn)
        self.assertEqual(self.search("report 57")["total"], 0)
        self.assertEqual(self.search("report 86")["total"], 1)

        self.codex.unlink()
        ledger.sync_reply_index(self.conn)
        self.assertEqual(self.search("report 86")["total"], 0)
