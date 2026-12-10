from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from history_miner_core.database import ArchiveIdentity, begin_ingest, ensure_schema, get_meta, open_history_db
from history_miner_core.models import SourceMemberRef
from history_miner_core.parser import parse_conversation
from history_miner_core.search import refresh_search_index, search_messages
from tests.helpers import make_conversation, make_message


class SearchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db_path = self.tmp / "history.db"
        self.writer = open_history_db(self.db_path, writable=True)
        ensure_schema(self.writer)
        self._counter = 0

    def tearDown(self):
        self.writer.close()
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
        safe = (token.replace("-", "a") + "x") * 64
        return ArchiveIdentity(sha256=safe[:64], basename=f"{token}.zip", byte_size=100)

    def _ingest_raw(self, token: str, raw: dict, *, normalization_version: int = 1):
        source = self._source(token)
        parsed = parse_conversation(raw, source)
        session = begin_ingest(
            self.writer,
            archive_identity=self._archive(token),
            normalization_version=normalization_version,
            parser_version="0.1.0",
        )
        session.add_member(source)
        session.add_conversation(parsed)
        return session.commit()

    def _simple_raw(self, conversation_id: str, text: str, *, role: str = "user", content_type: str = "text"):
        raw = make_conversation(conversation_id, text=text)
        node_id = f"{conversation_id}-node-1"
        raw["mapping"][node_id]["message"] = make_message(
            f"{conversation_id}-message-1",
            role=role,
            text=text,
            content_type=content_type,
        )
        raw["create_time"] = "2026-01-01T00:00:00+00:00"
        raw["update_time"] = f"2026-02-{self._counter + 1:02d}T00:00:00+00:00"
        self._counter += 1
        return raw

    def _readonly(self):
        return open_history_db(self.db_path, writable=False)

    def test_default_user_scope_returns_only_latest_active_user_authored(self):
        self._ingest_raw("a", self._simple_raw("user", "needle user", role="user"))
        self._ingest_raw("b", self._simple_raw("assistant", "needle assistant", role="assistant"))
        self._ingest_raw(
            "c",
            self._simple_raw(
                "context",
                "needle context",
                role="user",
                content_type="user_editable_context",
            ),
        )
        raw = self._simple_raw("branch", "active root", role="user")
        root = "branch-node-1"
        raw["mapping"]["alt"] = {
            "id": "alt",
            "parent": root,
            "children": [],
            "message": make_message("branch-alt", role="user", text="needle alternate"),
        }
        self._ingest_raw("d", raw)

        ro = self._readonly()
        try:
            result = search_messages(ro, "needle", "user")
        finally:
            ro.close()

        self.assertEqual([hit.conversation_id for hit in result.hits], ["user"])

    def test_sql_and_fts_metacharacters_are_literal_not_injection(self):
        self._ingest_raw("e", self._simple_raw("match", "OR 1 1", role="user"))
        self._ingest_raw("f", self._simple_raw("other", "totally unrelated", role="user"))
        refresh_search_index(self.writer)

        ro = self._readonly()
        try:
            result = search_messages(ro, '" OR 1=1 --', "user")
        finally:
            ro.close()

        self.assertEqual([hit.conversation_id for hit in result.hits], ["match"])

    def test_search_snippet_redacts_detected_fake_secret(self):
        secret = "sk-proj-FAKEFAKEFAKEFAKE1234567890"
        self._ingest_raw("g", self._simple_raw("secret", f"marker {secret} done", role="user"))

        ro = self._readonly()
        try:
            result = search_messages(ro, "marker", "user")
        finally:
            ro.close()

        self.assertEqual(len(result.hits), 1)
        self.assertNotIn(secret, result.hits[0].snippet)
        self.assertIn("[REDACTED]", result.hits[0].snippet)

    def test_fts_unavailable_uses_python_fallback(self):
        self._ingest_raw("h", self._simple_raw("fallback", "fallback needle", role="user"))
        with patch("history_miner_core.search.fts5_available", return_value=False):
            refreshed = refresh_search_index(self.writer)
        self.assertEqual(refreshed.state, "UNAVAILABLE")

        ro = self._readonly()
        try:
            result = search_messages(ro, "fallback needle", "user")
        finally:
            ro.close()
        self.assertEqual(result.backend, "python")
        self.assertEqual([hit.conversation_id for hit in result.hits], ["fallback"])

    def test_stale_index_falls_back_readonly_without_mutating_database(self):
        self._ingest_raw("i", self._simple_raw("first", "alpha", role="user"))
        refreshed = refresh_search_index(self.writer)
        if refreshed.state == "UNAVAILABLE":
            self.skipTest("FTS5 unavailable in this SQLite build")
        self._ingest_raw("j", self._simple_raw("second", "beta needle", role="user"))
        self.writer.close()
        before = hashlib.sha256(self.db_path.read_bytes()).hexdigest()

        ro = self._readonly()
        try:
            result = search_messages(ro, "beta needle", "user")
        finally:
            ro.close()
        after = hashlib.sha256(self.db_path.read_bytes()).hexdigest()

        self.assertEqual(result.backend, "python")
        self.assertEqual(result.index_state, "STALE")
        self.assertEqual([hit.conversation_id for hit in result.hits], ["second"])
        self.assertEqual(after, before)
        self.writer = open_history_db(self.db_path, writable=True)

    def test_index_revision_changes_only_after_successful_refresh(self):
        self._ingest_raw("k", self._simple_raw("one", "one", role="user"))
        evidence_revision = get_meta(self.writer, "evidence_revision")
        self.assertNotEqual(get_meta(self.writer, "search_index_revision"), evidence_revision)

        with patch("history_miner_core.search.fts5_available", return_value=False):
            unavailable = refresh_search_index(self.writer)
        self.assertEqual(unavailable.state, "UNAVAILABLE")
        self.assertNotEqual(get_meta(self.writer, "search_index_revision"), evidence_revision)

        refreshed = refresh_search_index(self.writer)
        if refreshed.state == "UNAVAILABLE":
            self.skipTest("FTS5 unavailable in this SQLite build")
        self.assertEqual(get_meta(self.writer, "search_index_revision"), evidence_revision)

    def test_fts_and_fallback_use_same_ordered_unicode_token_semantics(self):
        self._ingest_raw(
            "l",
            self._simple_raw("unicode", "ЋИРИЛИЦА Qwen3.5-9B radi dobro", role="user"),
        )
        refreshed = refresh_search_index(self.writer)
        if refreshed.state == "UNAVAILABLE":
            self.skipTest("FTS5 unavailable in this SQLite build")

        ro = self._readonly()
        try:
            fts = search_messages(ro, "ћирилица Qwen3.5-9B radi", "user")
            with patch(
                "history_miner_core.search._fts_candidates",
                side_effect=sqlite3.OperationalError("simulated corrupt index"),
            ):
                fallback = search_messages(ro, "ћирилица Qwen3.5-9B radi", "user")
        finally:
            ro.close()

        self.assertEqual([h.message_version_id for h in fts.hits], [h.message_version_id for h in fallback.hits])
        self.assertEqual([h.conversation_id for h in fallback.hits], ["unicode"])
        self.assertEqual(fts.backend, "fts5")
        self.assertEqual(fallback.backend, "python")

    def test_scope_all_excludes_old_normalization_versions(self):
        source = self._source("m")
        old = parse_conversation(self._simple_raw("norm", "oldnorm marker"), source)
        session = begin_ingest(
            self.writer,
            archive_identity=self._archive("m"),
            normalization_version=1,
            parser_version="0.1.0",
        )
        session.add_member(source)
        session.add_conversation(old)
        session.commit()

        new_raw = self._simple_raw("norm", "newnorm marker")
        new = parse_conversation(new_raw, source)
        session = begin_ingest(
            self.writer,
            archive_identity=self._archive("m"),
            normalization_version=2,
            parser_version="0.2.0",
        )
        session.add_member(source)
        session.add_conversation(new)
        session.commit()

        ro = self._readonly()
        try:
            old_result = search_messages(ro, "oldnorm", "all")
            new_result = search_messages(ro, "newnorm", "all")
        finally:
            ro.close()

        self.assertEqual(old_result.hits, ())
        self.assertEqual([hit.conversation_id for hit in new_result.hits], ["norm"])


if __name__ == "__main__":
    unittest.main()
