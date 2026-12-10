from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from history_miner_core.database import ArchiveIdentity, begin_ingest, ensure_schema, open_history_db, set_meta
from history_miner_core.models import SourceMemberRef
from history_miner_core.parser import parse_conversation
from history_miner_core.reports import (
    ReportOptions,
    generate_report_snapshot,
    neutralize_csv_cell,
    read_current_report_state,
)
from tests.helpers import make_conversation, make_message


DETERMINISTIC_FILES = {
    "conversations.csv",
    "activity_timeline.csv",
    "term_frequency.csv",
    "project_candidates.csv",
    "tool_events.csv",
    "summary.json",
    "schema_report.json",
    "privacy_report.json",
}
ALL_SNAPSHOT_FILES = DETERMINISTIC_FILES | {"report_manifest.json"}


class ReportTests(unittest.TestCase):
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
        sha = ((token + "x") * 64)[:64]
        return ArchiveIdentity(sha256=sha, basename=f"{token}.zip", byte_size=100)

    def _ingest(self, token: str, raw: dict) -> None:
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
        session.commit()

    def _conversation(
        self,
        conversation_id: str,
        text: str,
        *,
        title: str,
        message_time: str = "2026-09-20T10:00:00+00:00",
    ) -> dict:
        raw = make_conversation(conversation_id, title=title, text=text)
        node = raw["mapping"][f"{conversation_id}-node-1"]
        node["message"]["create_time"] = message_time
        raw["create_time"] = "2026-01-01T00:00:00+00:00"
        raw["update_time"] = f"2026-08-{self._counter + 1:02d}T00:00:00+00:00"
        self._counter += 1
        return raw

    def _seed_report_data(self) -> str:
        secret = "sk-proj-FAKEFAKEFAKEFAKE1234567890"
        self._ingest(
            "a",
            self._conversation(
                "c1",
                f"project: Demo {secret} marker Qwen3.5-9B",
                title=f"=Demo {secret}",
            ),
        )
        raw = self._conversation("c2", "ordinary", title="Normal")
        node = raw["mapping"]["c2-node-1"]
        node["message"] = make_message(
            "c2-message-1",
            role="tool",
            text="ignored",
            content_type="tool_result",
        )
        node["message"]["author"]["name"] = f"=GitHub {secret}"
        node["message"]["create_time"] = "2026-09-21T10:00:00+00:00"
        self._ingest("b", raw)
        return secret

    def _current_snapshot_dir(self, report_root: Path) -> Path:
        pointer = json.loads((report_root / "current.json").read_text(encoding="utf-8"))
        return report_root / pointer["snapshot"]

    def test_csv_formula_and_control_triggers_are_neutralized_display_only(self):
        values = [
            "=1+1",
            "+SUM(A1:A2)",
            "-1+2",
            "@cmd",
            "\tformula",
            "\rformula",
            "\nformula",
            "  =spaced",
            "＝full",
            "＋full",
            "－full",
            "＠full",
        ]
        for value in values:
            with self.subTest(value=repr(value)):
                self.assertEqual(neutralize_csv_cell(value), "'" + value)
        self.assertEqual(neutralize_csv_cell("safe"), "safe")
        self.assertEqual(neutralize_csv_cell(42), 42)

    def test_identical_evidence_produces_byte_identical_deterministic_files(self):
        self._seed_report_data()
        first = self.tmp / "reports-a"
        second = self.tmp / "reports-b"

        generate_report_snapshot(self.conn, first, ReportOptions())
        generate_report_snapshot(self.conn, second, ReportOptions())
        snap_a = self._current_snapshot_dir(first)
        snap_b = self._current_snapshot_dir(second)

        for name in sorted(DETERMINISTIC_FILES):
            self.assertEqual((snap_a / name).read_bytes(), (snap_b / name).read_bytes(), name)

    def test_source_derived_report_fields_are_redacted_and_csv_safe(self):
        secret = self._seed_report_data()
        report_root = self.tmp / "reports"
        generate_report_snapshot(self.conn, report_root, ReportOptions())
        snapshot = self._current_snapshot_dir(report_root)

        for name in DETERMINISTIC_FILES:
            rendered = (snapshot / name).read_text(encoding="utf-8")
            self.assertNotIn(secret, rendered, name)
            self.assertNotIn("FAKEFAKEFAKEFAKE1234567890", rendered, name)

        with (snapshot / "conversations.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        c1 = next(row for row in rows if row["conversation_id"] == "c1")
        self.assertTrue(c1["title"].startswith("'="))

        with (snapshot / "tool_events.csv").open(encoding="utf-8", newline="") as handle:
            tool_rows = list(csv.DictReader(handle))
        self.assertTrue(tool_rows[0]["tool_name"].startswith("'="))

    def test_failed_staging_leaves_previous_current_pointer_and_snapshot_unchanged(self):
        self._seed_report_data()
        report_root = self.tmp / "reports"
        generate_report_snapshot(self.conn, report_root, ReportOptions())
        pointer_before = (report_root / "current.json").read_bytes()
        snapshot_before = self._current_snapshot_dir(report_root)
        bytes_before = {name: (snapshot_before / name).read_bytes() for name in ALL_SNAPSHOT_FILES}

        set_meta(self.conn, "evidence_revision", "999")
        self.conn.commit()
        with patch("history_miner_core.reports._write_snapshot_files", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                generate_report_snapshot(self.conn, report_root, ReportOptions())

        self.assertEqual((report_root / "current.json").read_bytes(), pointer_before)
        for name, expected in bytes_before.items():
            self.assertEqual((snapshot_before / name).read_bytes(), expected, name)
        staging = [path for path in (report_root / "snapshots").iterdir() if path.name.startswith(".staging-")]
        self.assertEqual(staging, [])

    def test_complete_orphan_snapshot_is_harmless_until_current_pointer_switch(self):
        self._seed_report_data()
        report_root = self.tmp / "reports"
        generate_report_snapshot(self.conn, report_root, ReportOptions())
        pointer_before = (report_root / "current.json").read_bytes()

        set_meta(self.conn, "evidence_revision", "777")
        self.conn.commit()
        with patch("history_miner_core.reports._atomic_write_current", side_effect=OSError("crash-before-pointer")):
            with self.assertRaises(OSError):
                generate_report_snapshot(self.conn, report_root, ReportOptions())

        self.assertEqual((report_root / "current.json").read_bytes(), pointer_before)
        completed = [path for path in (report_root / "snapshots").iterdir() if not path.name.startswith(".staging-")]
        self.assertGreaterEqual(len(completed), 2)
        self.assertTrue(any(ALL_SNAPSHOT_FILES <= {child.name for child in path.iterdir()} for path in completed))

    def test_pointer_switch_occurs_only_after_complete_snapshot_exists(self):
        self._seed_report_data()
        report_root = self.tmp / "reports"
        observed = {"checked": False}

        def assert_complete(root: Path, pointer: dict[str, object]) -> None:
            snapshot = root / str(pointer["snapshot"])
            self.assertEqual({path.name for path in snapshot.iterdir()}, ALL_SNAPSHOT_FILES)
            observed["checked"] = True
            from history_miner_core import reports
            reports._atomic_write_current_real(root, pointer)

        with patch("history_miner_core.reports._atomic_write_current", side_effect=assert_complete):
            generate_report_snapshot(self.conn, report_root, ReportOptions())

        self.assertTrue(observed["checked"])

    def test_schema_report_contains_structural_counts_not_arbitrary_values(self):
        secret = self._seed_report_data()
        report_root = self.tmp / "reports"
        generate_report_snapshot(self.conn, report_root, ReportOptions())
        snapshot = self._current_snapshot_dir(report_root)
        schema_report = json.loads((snapshot / "schema_report.json").read_text(encoding="utf-8"))
        rendered = json.dumps(schema_report, ensure_ascii=False)

        self.assertNotIn(secret, rendered)
        self.assertIn("evidence_class_counts", schema_report)
        self.assertIn("content_type_counts", schema_report)
        self.assertIn("active_path_status_counts", schema_report)

    def test_report_current_state_requires_revision_analysis_and_options_match(self):
        self._seed_report_data()
        report_root = self.tmp / "reports"
        options = ReportOptions(top_term_limit=5)
        generate_report_snapshot(self.conn, report_root, options)
        self.assertEqual(read_current_report_state(report_root, self.conn, options), "CURRENT")

        set_meta(self.conn, "evidence_revision", "123")
        self.conn.commit()
        self.assertEqual(read_current_report_state(report_root, self.conn, options), "STALE")

        pointer = json.loads((report_root / "current.json").read_text(encoding="utf-8"))
        set_meta(self.conn, "evidence_revision", str(pointer["evidence_revision"]))
        set_meta(self.conn, "analysis_version", "999")
        self.conn.commit()
        self.assertEqual(read_current_report_state(report_root, self.conn, options), "STALE")

        set_meta(self.conn, "analysis_version", str(pointer["analysis_version"]))
        self.conn.commit()
        self.assertEqual(
            read_current_report_state(report_root, self.conn, ReportOptions(top_term_limit=6)),
            "STALE",
        )


if __name__ == "__main__":
    unittest.main()
