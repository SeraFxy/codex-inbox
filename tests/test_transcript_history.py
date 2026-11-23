import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ledger


def record(kind, second, **fields):
    return {"type": kind, "timestamp": f"2026-01-01T00:00:{second:02}Z", **fields}


def claude_assistant(second, text, stop="tool_use", **fields):
    return record("assistant", second, message={"content": [{"type": "text", "text": text}], "stop_reason": stop}, **fields)


class TranscriptHistoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def read(self, tool, records):
        path = self.root / (tool + ".jsonl")
        path.write_text("".join(json.dumps(row, separators=(",", ":")) + "\n" for row in records), encoding="utf-8")
        return ledger.transcript_history(tool, [str(path)])

    def test_claude_reads_precompaction_messages_and_keeps_summary_time_for_search(self):
        items, _ = self.read("claude", [
            claude_assistant(1, "Discard normal progress"),
            record("assistant", 1, message={"content": [{"type": "tool_use", "name": "Read"}]}),
            claude_assistant(2, "Completed earlier reply", "end_turn"),
            record("user", 3, message={"content": "Next question"}),
            claude_assistant(4, "Visible before compaction"),
            claude_assistant(5, "Hidden worker text", isSidechain=True),
            claude_assistant(6, "Still visible before compaction"),
            record("system", 7, subtype="compact_boundary"),
            record("user", 5, isCompactSummary=True, message={"content": "Summary:\nHandoff"}),
            claude_assistant(8, "After the first compaction"),
            record("system", 9, subtype="compact_boundary"),
            claude_assistant(10, "Completed later reply", "end_turn"),
        ])
        self.assertEqual(
            [(m["kind"], m["text"], m.get("progress", False)) for m in items],
            [
                ("it", "Completed earlier reply", False),
                ("it", "Visible before compaction", True),
                ("it", "Still visible before compaction", True),
                ("handoff", "Handoff", False),
                ("it", "After the first compaction", True),
                ("handoff", "", False),
                ("it", "Completed later reply", False),
            ],
        )
        self.assertEqual(items[3]["ts"] - items[3]["summaryTs"], 2)
        self.assertEqual([m["ts"] for m in items], sorted(m["ts"] for m in items))

    def test_legacy_summary_without_boundary_and_codex_compaction(self):
        legacy, _ = self.read("claude", [
            claude_assistant(1, "Before the old summary"),
            record("user", 2, isCompactSummary=True, message={"content": "Summary:\nOld handoff"}),
        ])
        self.assertEqual([(m["kind"], m["text"]) for m in legacy],
                         [("it", "Before the old summary"), ("handoff", "Old handoff")])

        codex, _ = self.read("codex", [
            record("event_msg", 1, payload={"type": "task_complete", "last_agent_message": "Earlier answer"}),
            record("response_item", 2, payload={"type": "message", "role": "assistant", "phase": "commentary",
                                                 "content": [{"type": "output_text", "text": "Before compaction"}]}),
            record("compacted", 3, payload={"replacement_history": [{"role": "assistant", "content": "Internal"}]}),
            record("event_msg", 4, payload={"type": "task_complete", "last_agent_message": "Later answer"}),
        ])
        self.assertEqual([(m["kind"], m["text"]) for m in codex],
                         [("it", "Earlier answer"), ("it", "Before compaction"), ("handoff", ""), ("it", "Later answer")])

    def test_long_paste_reads_cache_or_transcript_and_preserves_message_ids(self):
        original = "<script>plain text</script>\n" + "长" * 9000
        inline = "Another pasted\nparagraph"
        digest = hashlib.sha256(original.encode()).hexdigest()[:16]
        cache = self.root / "cache"
        cache.mkdir()
        (cache / (digest + ".txt")).write_text(original, encoding="utf-8")
        display = "Start [Pasted text #2 +1 lines] then [Pasted text #1 +1 lines] end"
        history = self.root / "history.jsonl"
        row = record("user", 2)
        at = ledger.parse_iso(row["timestamp"])
        entry = {"sessionId": "example", "timestamp": int(at * 1000), "display": display, "pastedContents": {
            "1": {"type": "text", "contentHash": digest},
            "2": {"type": "text", "content": inline},
        }}
        history.write_text(json.dumps(entry) + "\n", encoding="utf-8")
        key = "claude:example"
        prev_text = display + "\n" + inline
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.executescript(ledger.SCHEMA)
        conn.executemany("INSERT INTO prompts VALUES (?, ?, 'claude', ?, ?, '', '', 'Title')", [
            ("id1", key, at, prev_text), ("id2", key, at + 1, "Follow-up"),
        ])
        prompts = conn.execute("SELECT * FROM prompts ORDER BY ts").fetchall()
        wrapped = f'<pasted_content id="internal">\n{original}\n</pasted_content id="internal">'
        _, blocks = self.read("claude", [record("user", 2, message={"content": wrapped})])
        with patch.object(ledger, "CLAUDE_HISTORY", history), patch.object(ledger, "CLAUDE_PASTE_CACHE", cache):
            from_cache = ledger.claude_paste_overrides(key, prompts, [])
        with patch.object(ledger, "CLAUDE_HISTORY", history), patch.object(ledger, "CLAUDE_PASTE_CACHE", self.root / "missing"):
            from_log = ledger.claude_paste_overrides(key, prompts, blocks)
            missing = ledger.claude_paste_overrides(key, prompts, [])
        self.assertEqual(from_cache, from_log)
        self.assertEqual(missing["id1"], ("Start " + inline + " then [Pasted text #1 +1 lines] end", True))
        with patch.object(ledger, "codex_extras", return_value=({}, {})), patch.object(ledger, "codex_threads", return_value={}):
            before, = ledger.prompt_rows_to_items(conn, prompts, at)
            after, = ledger.prompt_rows_to_items(conn, prompts, at, from_log)
        self.assertEqual(after["text"], f"Start {inline} then {original} end\nFollow-up")
        self.assertEqual(after["id"], before["id"])
        self.assertFalse(after["missingPaste"])

    def test_paste_without_input_history_requires_an_unambiguous_match(self):
        at = 100
        key = "claude:example"
        rows = [{"id": "paste", "ts": at, "text": "Read [Pasted text #1 +1 lines] please"}]
        wrong_shape = (at, ["Ignore ", "wrong\npaste", " please"])
        old = (at - 10, ["Read ", "older\npaste", " please"])
        good = (at, ["Read ", "correct\npaste", " please"])
        with patch.object(ledger, "CLAUDE_HISTORY", self.root / "missing"):
            self.assertEqual(ledger.claude_paste_overrides(key, rows, [wrong_shape, old, good]),
                             {"paste": ("Read correct\npaste please", False)})
            self.assertEqual(ledger.claude_paste_overrides(key, rows, [good, (at, ["Read ", "other\npaste", " please"])]),
                             {"paste": (rows[0]["text"], True)})
