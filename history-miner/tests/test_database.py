from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from history_miner_core.database import (
    DatabaseBusyError,
    NotHistoryMinerDatabaseError,
    UnsupportedSchemaError,
    begin_immediate,
    ensure_schema,
    get_meta,
    open_history_db,
    sqlite_readonly_uri,
)
from history_miner_core.models import (
    ANALYSIS_VERSION,
    APPLICATION_ID,
    NORMALIZATION_VERSION,
    SCHEMA_VERSION,
)


class DatabaseIdentityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _create_history_db(self, name: str = "history.db") -> Path:
        path = self.tmp / name
        conn = open_history_db(path, writable=True)
        try:
            ensure_schema(conn)
        finally:
            conn.close()
        return path

    def test_new_database_has_history_miner_identity_and_hardening(self):
        path = self.tmp / "history.db"
        conn = open_history_db(path, writable=True)
        try:
            ensure_schema(conn)
            self.assertEqual(conn.execute("PRAGMA application_id").fetchone()[0], APPLICATION_ID)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA trusted_schema").fetchone()[0], 0)
            self.assertEqual(get_meta(conn, "schema_version"), str(SCHEMA_VERSION))
            self.assertEqual(
                get_meta(conn, "active_normalization_version"),
                str(NORMALIZATION_VERSION),
            )
            self.assertEqual(get_meta(conn, "analysis_version"), str(ANALYSIS_VERSION))
            self.assertEqual(get_meta(conn, "evidence_revision"), "0")
            self.assertEqual(get_meta(conn, "search_index_revision"), "0")
        finally:
            conn.close()

    def test_arbitrary_sqlite_database_is_refused_without_mutation(self):
        path = self.tmp / "other.sqlite"
        raw = sqlite3.connect(path)
        raw.execute("CREATE TABLE unrelated(value TEXT)")
        raw.execute("INSERT INTO unrelated VALUES ('keep-me')")
        raw.commit()
        raw.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()

        with self.assertRaises(NotHistoryMinerDatabaseError):
            open_history_db(path, writable=True)

        after = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(after, before)
        raw = sqlite3.connect(path)
        try:
            self.assertEqual(raw.execute("SELECT value FROM unrelated").fetchone()[0], "keep-me")
        finally:
            raw.close()

    def test_newer_history_miner_schema_is_refused_without_mutation(self):
        path = self._create_history_db()
        raw = sqlite3.connect(path)
        raw.execute("PRAGMA user_version = 999")
        raw.commit()
        raw.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()

        with self.assertRaises(UnsupportedSchemaError):
            open_history_db(path, writable=True)

        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_readonly_connection_handles_uri_sensitive_path_and_rejects_writes(self):
        path = self._create_history_db("history č # space.db")
        conn = open_history_db(path, writable=False)
        try:
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "1")
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO meta(key, value) VALUES ('x', 'y')")
        finally:
            conn.close()

    def test_readonly_uri_percent_encodes_hash_question_and_unicode(self):
        candidate = self.tmp / "č folder" / "a#b?c.db"
        uri = sqlite_readonly_uri(candidate)
        self.assertIn("%23", uri)
        self.assertIn("%3F", uri)
        self.assertIn("%C4%8D", uri.upper())
        self.assertTrue(uri.endswith("?mode=ro"))

    def test_busy_timeout_is_bounded_and_does_not_corrupt_database(self):
        path = self._create_history_db()
        first = open_history_db(path, writable=True, busy_timeout_ms=100)
        second = open_history_db(path, writable=True, busy_timeout_ms=100)
        try:
            begin_immediate(first)
            started = time.monotonic()
            with self.assertRaises(DatabaseBusyError):
                begin_immediate(second)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 1.0)
            first.rollback()
            self.assertEqual(first.execute("PRAGMA quick_check").fetchone()[0], "ok")
        finally:
            first.close()
            second.close()


if __name__ == "__main__":
    unittest.main()

from history_miner_core.database import (
    ArchiveIdentity,
    IngestConflictError,
    begin_ingest,
)
from history_miner_core.models import SourceMemberRef
from history_miner_core.parser import parse_conversation
from tests.helpers import make_conversation


class StreamingIngestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db_path = self.tmp / "history.db"
        self.conn = open_history_db(self.db_path, writable=True)
        ensure_schema(self.conn)

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _archive(self, token: str, *, size: int = 100) -> ArchiveIdentity:
        return ArchiveIdentity(
            sha256=(token * 64)[:64],
            basename=f"{token}.zip",
            byte_size=size,
        )

    def _source(self, name: str, entry: int) -> SourceMemberRef:
        return SourceMemberRef(
            logical_name=name,
            nested_path="",
            member_size=100,
            compressed_size=50,
            entry_path=(entry,),
        )

    def _parsed(self, conversation_id: str, source: SourceMemberRef, *, text: str = "hello", raw_extra=None):
        raw = make_conversation(conversation_id, text=text)
        if raw_extra:
            raw["mapping"][f"{conversation_id}-node-1"].update(raw_extra)
        return parse_conversation(raw, source)

    def _ingest(self, archive, normalization_version, sources_and_conversations):
        session = begin_ingest(
            self.conn,
            archive_identity=archive,
            normalization_version=normalization_version,
            parser_version="0.1.0",
        )
        if session.unchanged:
            return session.commit()
        for source, conversations in sources_and_conversations:
            session.add_member(source)
            for conversation in conversations:
                session.add_conversation(conversation)
        return session.commit()

    def test_exact_archive_same_normalization_is_idempotent(self):
        archive = self._archive("a")
        source = self._source("conversations.json", 0)
        parsed = self._parsed("c1", source)

        first = self._ingest(archive, 1, [(source, [parsed])])
        counts_before = {
            table: self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("archives", "conversation_observations", "message_observations")
        }
        second = self._ingest(archive, 1, [])
        counts_after = {
            table: self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in counts_before
        }

        self.assertEqual(first.evidence, "COMMITTED")
        self.assertEqual(second.evidence, "UNCHANGED")
        self.assertEqual(counts_after, counts_before)

    def test_normalization_v2_adds_interpretation_not_source_archive(self):
        archive = self._archive("b")
        source = self._source("conversations.json", 0)
        parsed = self._parsed("c1", source)

        self._ingest(archive, 1, [(source, [parsed])])
        self._ingest(archive, 2, [(source, [parsed])])

        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM archives").fetchone()[0], 1)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM conversation_observations").fetchone()[0],
            2,
        )
        self.assertEqual(
            {
                row[0]
                for row in self.conn.execute(
                    "SELECT normalization_version FROM conversation_observations"
                )
            },
            {1, 2},
        )

    def test_identical_duplicate_node_across_shards_has_one_observation_and_all_sources(self):
        archive = self._archive("c")
        source_a = self._source("conversations-1.json", 0)
        source_b = self._source("conversations-2.json", 1)
        parsed_a = self._parsed("c1", source_a)
        parsed_b = self._parsed("c1", source_b)

        self._ingest(
            archive,
            1,
            [(source_a, [parsed_a]), (source_b, [parsed_b])],
        )

        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM message_observations").fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM message_observation_sources").fetchone()[0],
            2,
        )
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM conversation_observation_sources").fetchone()[0],
            2,
        )

    def test_same_source_conflicting_canonical_node_rolls_back_whole_archive(self):
        archive = self._archive("d")
        source_a = self._source("conversations-1.json", 0)
        source_b = self._source("conversations-2.json", 1)
        parsed_a = self._parsed("c1", source_a, text="first")
        parsed_b = self._parsed("c1", source_b, text="conflict")

        session = begin_ingest(
            self.conn,
            archive_identity=archive,
            normalization_version=1,
            parser_version="0.1.0",
        )
        session.add_member(source_a)
        session.add_conversation(parsed_a)
        session.add_member(source_b)
        with self.assertRaises(IngestConflictError):
            session.add_conversation(parsed_b)

        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM archives WHERE archive_sha256 = ?", (archive.sha256,)).fetchone()[0],
            0,
        )
        self.assertEqual(self.conn.execute("PRAGMA quick_check").fetchone()[0], "ok")

    def test_json_key_order_only_does_not_create_false_revision_or_conflict(self):
        archive = self._archive("e")
        source_a = self._source("conversations-1.json", 0)
        source_b = self._source("conversations-2.json", 1)
        raw_a = make_conversation("c1")
        node = raw_a["mapping"]["c1-node-1"]
        raw_b = {
            "mapping": {
                "c1-node-1": {
                    "message": node["message"],
                    "children": node["children"],
                    "parent": node["parent"],
                    "id": node["id"],
                }
            },
            "current_node": raw_a["current_node"],
            "title": raw_a["title"],
            "id": raw_a["id"],
        }
        parsed_a = parse_conversation(raw_a, source_a)
        parsed_b = parse_conversation(raw_b, source_b)

        self._ingest(archive, 1, [(source_a, [parsed_a]), (source_b, [parsed_b])])

        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM message_versions").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM message_observations").fetchone()[0], 1)

    def test_normalized_version_can_be_shared_across_different_source_fingerprints(self):
        source_a = self._source("conversations.json", 0)
        source_b = self._source("conversations.json", 0)
        parsed_a = self._parsed("c1", source_a, raw_extra={"source_only": "A"})
        parsed_b = self._parsed("c1", source_b, raw_extra={"source_only": "B"})

        self._ingest(self._archive("f"), 1, [(source_a, [parsed_a])])
        self._ingest(self._archive("g"), 1, [(source_b, [parsed_b])])

        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM message_versions").fetchone()[0], 1)
        rows = self.conn.execute(
            "SELECT source_node_fingerprint FROM message_observations ORDER BY archive_id"
        ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0][0], rows[1][0])

    def test_foreign_key_enforcement_rejects_orphan_message_observation(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                """
                INSERT INTO message_observations(
                    archive_id, normalization_version, conversation_id, node_id,
                    message_version_id, source_node_fingerprint, is_active_path,
                    extraction_status, evidence_class
                ) VALUES (999, 1, 'c', 'n', 999, 'x', 1, 'ok', 'user-authored')
                """
            )


if __name__ == "__main__":
    unittest.main()

class LatestSeenTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db_path = self.tmp / "history.db"
        self.conn = open_history_db(self.db_path, writable=True)
        ensure_schema(self.conn)

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _archive(self, token: str) -> ArchiveIdentity:
        return ArchiveIdentity(sha256=(token * 64)[:64], basename=f"{token}.zip", byte_size=100)

    def _source(self, token: str) -> SourceMemberRef:
        return SourceMemberRef(
            logical_name=f"conversations-{token}.json",
            nested_path="",
            member_size=100,
            compressed_size=50,
            entry_path=(0,),
        )

    def _raw(self, *, text: str, update: str, current: str | None = None, include_alt: bool = False):
        raw = make_conversation("c1", text=text)
        raw["create_time"] = "2026-01-01T00:00:00+00:00"
        raw["update_time"] = update
        root_id = "c1-node-1"
        if include_alt:
            raw["mapping"]["alt"] = {
                "id": "alt",
                "parent": root_id,
                "children": [],
                "message": make_conversation("tmp", text="alternate")["mapping"]["tmp-node-1"]["message"],
            }
        if current is not None:
            raw["current_node"] = current
        return raw

    def _ingest_raw(self, token: str, raw: dict):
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

    def _preferred_text(self) -> str | None:
        row = self.conn.execute(
            """
            SELECT mv.text
            FROM messages m
            JOIN message_versions mv
              ON mv.message_version_id = m.preferred_message_version_id
            WHERE m.conversation_id = 'c1' AND m.is_active_path = 1
            ORDER BY m.node_id
            LIMIT 1
            """
        ).fetchone()
        return None if row is None else row[0]

    def test_later_source_revision_is_preferred_and_earlier_revision_survives(self):
        self._ingest_raw("h", self._raw(text="old", update="2026-02-01T00:00:00+00:00"))
        self._ingest_raw("i", self._raw(text="new", update="2026-03-01T00:00:00+00:00"))

        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM message_versions").fetchone()[0], 2)
        self.assertEqual(self._preferred_text(), "new")
        status = self.conn.execute(
            "SELECT latest_seen_status FROM conversations WHERE conversation_id='c1'"
        ).fetchone()[0]
        self.assertEqual(status, "resolved")

    def test_active_path_state_can_change_across_exports_and_projection_uses_latest(self):
        first = self._raw(
            text="root",
            update="2026-02-01T00:00:00+00:00",
            current="c1-node-1",
            include_alt=True,
        )
        second = self._raw(
            text="root",
            update="2026-03-01T00:00:00+00:00",
            current="alt",
            include_alt=True,
        )
        self._ingest_raw("j", first)
        self._ingest_raw("k", second)

        historical = self.conn.execute(
            """
            SELECT a.basename, mo.node_id, mo.is_active_path
            FROM message_observations mo
            JOIN archives a ON a.archive_id = mo.archive_id
            WHERE mo.conversation_id='c1' AND mo.node_id='alt'
            ORDER BY a.basename
            """
        ).fetchall()
        self.assertEqual([(r[0], r[2]) for r in historical], [("j.zip", 0), ("k.zip", 1)])
        projected = self.conn.execute(
            "SELECT is_active_path FROM messages WHERE conversation_id='c1' AND node_id='alt'"
        ).fetchone()[0]
        self.assertEqual(projected, 1)

    def test_absence_from_later_export_is_not_deletion_but_leaves_projection(self):
        older = self._raw(text="root", update="2026-02-01T00:00:00+00:00", include_alt=True)
        newer = self._raw(text="root", update="2026-03-01T00:00:00+00:00", include_alt=False)
        self._ingest_raw("l", older)
        self._ingest_raw("m", newer)

        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM message_versions WHERE conversation_id='c1' AND node_id='alt'"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM messages WHERE conversation_id='c1' AND node_id='alt'"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM messages WHERE conversation_id='c1' AND node_id='c1-node-1'"
            ).fetchone()[0],
            1,
        )

    def test_older_export_ingested_after_newer_does_not_regress_projection(self):
        self._ingest_raw("n", self._raw(text="new", update="2026-03-01T00:00:00+00:00"))
        self._ingest_raw("o", self._raw(text="old", update="2026-02-01T00:00:00+00:00"))

        self.assertEqual(self._preferred_text(), "new")

    def test_tied_equivalent_observations_choose_deterministic_archive_hash(self):
        timestamp = "2026-03-01T00:00:00+00:00"
        raw = self._raw(text="same", update=timestamp)
        self._ingest_raw("u", raw)
        self._ingest_raw("t", raw)

        row = self.conn.execute(
            """
            SELECT c.latest_seen_status, a.archive_sha256
            FROM conversations c
            JOIN conversation_observations co
              ON co.conversation_observation_id = c.preferred_conversation_observation_id
            JOIN archives a ON a.archive_id = co.archive_id
            WHERE c.conversation_id='c1'
            """
        ).fetchone()
        self.assertEqual(row[0], "resolved")
        self.assertEqual(row[1], ("t" * 64)[:64])

    def test_tied_conflicting_chronology_is_ambiguous(self):
        timestamp = "2026-03-01T00:00:00+00:00"
        self._ingest_raw("p", self._raw(text="one", update=timestamp))
        self._ingest_raw("q", self._raw(text="two", update=timestamp))

        row = self.conn.execute(
            """
            SELECT latest_seen_status, preferred_conversation_observation_id
            FROM conversations WHERE conversation_id='c1'
            """
        ).fetchone()
        self.assertEqual(row[0], "ambiguous")
        self.assertIsNone(row[1])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id='c1'").fetchone()[0],
            0,
        )

    def test_projection_selects_one_conversation_observation_without_cross_export_node_mixing(self):
        older = self._raw(text="older-root", update="2026-02-01T00:00:00+00:00", include_alt=True)
        older["mapping"]["alt"]["message"]["create_time"] = 1_900_000_000
        newer = self._raw(text="newer-root", update="2026-03-01T00:00:00+00:00", include_alt=False)
        self._ingest_raw("r", older)
        self._ingest_raw("s", newer)

        projected_nodes = {
            row[0]
            for row in self.conn.execute(
                "SELECT node_id FROM messages WHERE conversation_id='c1'"
            )
        }
        self.assertEqual(projected_nodes, {"c1-node-1"})
        self.assertEqual(self._preferred_text(), "newer-root")
