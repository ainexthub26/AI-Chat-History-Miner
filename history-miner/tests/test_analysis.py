from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from history_miner_core.analysis import (
    build_activity_timeline,
    build_project_candidates,
    build_summary,
    build_term_frequency,
    build_tool_events,
    tokenize_for_analysis,
)
from history_miner_core.database import ArchiveIdentity, begin_ingest, ensure_schema, open_history_db
from history_miner_core.models import SourceMemberRef
from history_miner_core.parser import parse_conversation
from tests.helpers import make_conversation, make_message


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db_path = self.tmp / "history.db"
        self.conn = open_history_db(self.db_path, writable=True)
        ensure_schema(self.conn)
        self._counter = 0

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _source(self, token: str) -> SourceMemberRef:
        return SourceMemberRef(
            logical_name=f"conversations-{token}.json",
            nested_path="",
            member_size=100,
            compressed_size=50,
            entry_path=(0,),
        )

    def _archive(self, token: str) -> ArchiveIdentity:
        value = ((token + "x") * 64)[:64]
        return ArchiveIdentity(sha256=value, basename=f"{token}.zip", byte_size=100)

    def _ingest(self, token: str, raw: dict):
        source = self._source(token)
        parsed = parse_conversation(raw, source)
        session = begin_ingest(
            self.conn,
            archive_identity=self._archive(token),
            normalization_version=1,
            parser_version="0.1.0",
        )
        session.add_member(source)
        session.add_conversation(parsed)
        return session.commit()

    def _raw(
        self,
        conversation_id: str,
        text: str,
        *,
        role: str = "user",
        content_type: str = "text",
        title: str | None = None,
        message_time: str = "2026-09-20T10:00:00+00:00",
    ) -> dict:
        raw = make_conversation(conversation_id, title=title, text=text)
        node = raw["mapping"][f"{conversation_id}-node-1"]
        node["message"] = make_message(
            f"{conversation_id}-message-1",
            role=role,
            text=text,
            content_type=content_type,
        )
        node["message"]["create_time"] = message_time
        raw["create_time"] = "2026-01-01T00:00:00+00:00"
        raw["update_time"] = f"2026-08-{self._counter + 1:02d}T00:00:00+00:00"
        self._counter += 1
        return raw

    def test_technical_identifier_tokenizer_preserves_r4_examples(self):
        tokens = tokenize_for_analysis("Qwen3.5-9B WAN2.2 local-ai-task-router RTX_3070 ordinary")
        by_display = {token.display: token for token in tokens}
        for value in ("Qwen3.5-9B", "WAN2.2", "local-ai-task-router", "RTX_3070"):
            self.assertEqual(by_display[value].kind, "technical_identifier")
        self.assertEqual(by_display["ordinary"].kind, "word")

    def test_default_term_metrics_ignore_assistant_context_and_alternate_repetition(self):
        self._ingest("a", self._raw("user", "alpha beta", role="user"))
        self._ingest("b", self._raw("assistant", "alpha alpha", role="assistant"))
        self._ingest(
            "c",
            self._raw("context", "alpha alpha", role="user", content_type="user_editable_context"),
        )
        branch = self._raw("branch", "beta", role="user")
        root = "branch-node-1"
        branch["mapping"]["alt"] = {
            "id": "alt",
            "parent": root,
            "children": [],
            "message": make_message("branch-alt", role="user", text="alpha alpha"),
        }
        self._ingest("d", branch)

        rows = {row.normalized_term: row for row in build_term_frequency(self.conn)}

        self.assertEqual(rows["alpha"].message_count, 1)
        self.assertEqual(rows["alpha"].conversation_count, 1)
        self.assertEqual(rows["beta"].message_count, 2)

    def test_detected_secret_fragments_do_not_enter_terms_projects_or_summary(self):
        secret = "sk-proj-FAKEFAKEFAKEFAKE1234567890"
        self._ingest("e", self._raw("p1", f"project: Demo {secret} marker", title="Demo"))
        self._ingest("f", self._raw("p2", f"projekat: Demo {secret} marker", title="Demo"))

        terms = repr(build_term_frequency(self.conn))
        projects = repr(build_project_candidates(self.conn))
        summary = repr(build_summary(self.conn))

        for rendered in (terms, projects, summary):
            self.assertNotIn(secret, rendered)
            self.assertNotIn("FAKEFAKEFAKEFAKE1234567890", rendered)

    def test_project_candidate_confidence_rules_are_exact(self):
        self._ingest("g", self._raw("m1", "project: History Miner", title="One"))
        self._ingest("h", self._raw("m2", "projekat: History Miner", title="Two"))
        self._ingest("i", self._raw("l1", "WAN2.2 render", title="WAN Lab"))
        self._ingest("j", self._raw("l2", "WAN2.2 test", title="WAN Lab"))
        self._ingest("k", self._raw("solo", "ordinary notes", title="Solo Project"))

        rows = {(row.normalized_label, row.confidence): row for row in build_project_candidates(self.conn)}

        self.assertIn(("history miner", "MEDIUM"), rows)
        self.assertIn(("wan lab", "LOW"), rows)
        self.assertFalse(any(row.display_label == "Solo Project" for row in rows.values()))
        self.assertFalse(any(row.confidence == "HIGH" for row in rows.values()))

    def test_structured_tool_event_is_distinct_from_ordinary_text_mention(self):
        self._ingest("l", self._raw("mention", "Please use GitHub", role="user"))
        raw = self._raw("event", "ignored structured body", role="tool", content_type="tool_result")
        node = raw["mapping"]["event-node-1"]
        node["message"]["author"]["name"] = "GitHub"
        self._ingest("m", raw)

        events = build_tool_events(self.conn)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].tool_name, "GitHub")
        self.assertEqual(events[0].conversation_id, "event")

    def test_display_form_is_lexicographically_smallest_original_surface(self):
        self._ingest("n", self._raw("case1", "Qwen3.5-9B", role="user"))
        self._ingest("o", self._raw("case2", "QWEN3.5-9B", role="user"))

        row = next(row for row in build_term_frequency(self.conn) if row.normalized_term == "qwen3.5-9b")

        self.assertEqual(row.display_form, "QWEN3.5-9B")
        self.assertEqual(row.message_count, 2)

    def test_activity_timeline_uses_user_message_utc_date(self):
        self._ingest(
            "p",
            self._raw("day1", "one", message_time="2026-09-20T23:30:00+00:00"),
        )
        self._ingest(
            "q",
            self._raw("day2", "two", message_time="2026-09-21T00:30:00+00:00"),
        )

        timeline = build_activity_timeline(self.conn)

        self.assertEqual(
            [(row.date_utc, row.user_message_count, row.conversation_count) for row in timeline],
            [("2026-09-20", 1, 1), ("2026-09-21", 1, 1)],
        )


if __name__ == "__main__":
    unittest.main()
