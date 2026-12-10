from __future__ import annotations

import hashlib
import json
import warnings
import zipfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from history_miner_core.archive import inspect_archive
from history_miner_core.models import InspectStatus, ResourceLimits
from tests.helpers import make_conversation, write_export_zip


class DirectArchiveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_reads_direct_conversations_json(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {"conversations.json": [make_conversation("c1"), make_conversation("c2")]},
        )
        result = inspect_archive(path, ResourceLimits())
        self.assertEqual(result.status, InspectStatus.READY)
        self.assertEqual(result.conversation_member_count, 1)
        self.assertEqual(result.conversation_count, 2)
        self.assertEqual(result.member_names, ("conversations.json",))

    def test_reads_numbered_shards_in_natural_order(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {
                "conversations-10.json": [make_conversation("c10")],
                "conversations-2.json": [make_conversation("c2")],
                "conversations-001.json": [make_conversation("c1")],
            },
        )
        result = inspect_archive(path, ResourceLimits())
        self.assertEqual(result.status, InspectStatus.READY)
        self.assertEqual(result.conversation_count, 3)
        self.assertEqual(
            result.member_names,
            ("conversations-001.json", "conversations-2.json", "conversations-10.json"),
        )

    def test_filename_alone_is_not_proof_of_conversation_json(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {"conversations.json": {"not": "an array"}},
        )
        result = inspect_archive(path, ResourceLimits())
        self.assertEqual(result.status, InspectStatus.BLOCKED)
        self.assertIn("INVALID_CONVERSATION_JSON", {w.code for w in result.warnings})

    def test_conversation_array_items_must_have_conversation_shape(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {"conversations.json": [{"id": "c1", "not_mapping": {}}]},
        )
        result = inspect_archive(path, ResourceLimits())
        self.assertEqual(result.status, InspectStatus.BLOCKED)
        self.assertIn("INVALID_CONVERSATION_RECORD", {w.code for w in result.warnings})

    def test_conversation_record_requires_nonempty_string_id(self):
        invalid_ids = (None, "", 123)
        for invalid_id in invalid_ids:
            with self.subTest(invalid_id=invalid_id):
                record = {"id": invalid_id, "mapping": {}}
                path = write_export_zip(
                    self.tmp / f"invalid-{type(invalid_id).__name__}.zip",
                    {"conversations.json": [record]},
                )
                result = inspect_archive(path, ResourceLimits())
                self.assertEqual(result.status, InspectStatus.BLOCKED)
                self.assertIn(
                    "INVALID_CONVERSATION_RECORD",
                    {w.code for w in result.warnings},
                )

    def test_duplicate_member_names_have_distinct_source_entry_identity(self):
        path = self.tmp / "duplicate-members.zip"
        payload = json.dumps([make_conversation("c1")]).encode("utf-8")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("conversations.json", payload)
                archive.writestr("conversations.json", payload)

        result = inspect_archive(path, ResourceLimits())

        self.assertEqual(result.status, InspectStatus.READY_WITH_WARNINGS)
        self.assertIn(
            "DUPLICATE_CONVERSATION_MEMBER_NAME",
            {w.code for w in result.warnings},
        )
        self.assertEqual(len(result.member_refs), 2)
        self.assertEqual(
            {ref.entry_path for ref in result.member_refs},
            {(0,), (1,)},
        )

    def test_duplicate_numeric_shard_index_is_diagnosed(self):
        path = write_export_zip(
            self.tmp / "duplicate-shard-index.zip",
            {
                "conversations-1.json": [make_conversation("c1")],
                "conversations-01.json": [make_conversation("c2")],
            },
        )

        result = inspect_archive(path, ResourceLimits())

        self.assertEqual(result.status, InspectStatus.READY_WITH_WARNINGS)
        self.assertIn(
            "DUPLICATE_CONVERSATION_SHARD_INDEX",
            {w.code for w in result.warnings},
        )

    def test_hash_and_parse_use_the_same_open_source_handle(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {"conversations.json": [make_conversation("original")]},
        )
        original_bytes = path.read_bytes()
        replacement = write_export_zip(
            self.tmp / "replacement.zip",
            {
                "conversations.json": [
                    make_conversation("replacement-1"),
                    make_conversation("replacement-2"),
                ]
            },
        ).read_bytes()
        expected_hash = hashlib.sha256(original_bytes).hexdigest()
        original_open = Path.open
        source_path = path.resolve()

        class ReplaceOnClose:
            def __init__(self, stream):
                self._stream = stream
                self._closed = False

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                self.close()
                return False

            def close(self):
                if self._closed:
                    return
                self._closed = True
                self._stream.close()
                with open(source_path, "wb") as target:
                    target.write(replacement)

            def __getattr__(self, name):
                return getattr(self._stream, name)

        def open_with_replacement(candidate, *args, **kwargs):
            stream = original_open(candidate, *args, **kwargs)
            mode = args[0] if args else kwargs.get("mode", "r")
            if Path(candidate).resolve() == source_path and mode == "rb":
                return ReplaceOnClose(stream)
            return stream

        with patch.object(Path, "open", open_with_replacement):
            result = inspect_archive(path, ResourceLimits())

        self.assertEqual(result.archive_sha256, expected_hash)
        self.assertEqual(result.conversation_count, 1)

    def test_archive_sha256_matches_exact_zip_bytes(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {"conversations.json": [make_conversation("c1")]},
        )
        expected = hashlib.sha256(path.read_bytes()).hexdigest()
        result = inspect_archive(path, ResourceLimits())
        self.assertEqual(result.archive_sha256, expected)


if __name__ == "__main__":
    unittest.main()

class ArchiveSafetyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_reads_privacy_portal_chatgpt_nested_bundle(self):
        from tests.helpers import write_nested_export_zip

        path = write_nested_export_zip(
            self.tmp / "export.zip",
            nested_member_name=(
                "User Online Activity/"
                "Conversations__aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-chatgpt-0001.zip"
            ),
            nested_members={
                "conversations-000.json": [make_conversation("c1")],
                "conversations-001.json": [make_conversation("c2")],
            },
        )

        result = inspect_archive(path, ResourceLimits())

        self.assertEqual(result.status, InspectStatus.READY)
        self.assertEqual(result.conversation_count, 2)
        self.assertEqual(result.conversation_member_count, 2)
        self.assertEqual(
            result.member_names,
            (
                "User Online Activity/Conversations__aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-chatgpt-0001.zip!conversations-000.json",
                "User Online Activity/Conversations__aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-chatgpt-0001.zip!conversations-001.json",
            ),
        )

    def test_reads_bounded_nested_conversation_zip(self):
        from tests.helpers import write_nested_export_zip

        path = write_nested_export_zip(
            self.tmp / "export.zip",
            nested_member_name="Conversations__part-001.zip",
            nested_members={"conversations-001.json": [make_conversation("c1")]},
        )
        result = inspect_archive(path, ResourceLimits())
        self.assertEqual(result.status, InspectStatus.READY)
        self.assertEqual(result.conversation_count, 1)
        self.assertEqual(
            result.member_names,
            ("Conversations__part-001.zip!conversations-001.json",),
        )

    def test_unrelated_conversation_named_zip_is_not_treated_as_export_bundle(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {
                "conversations.json": [make_conversation("c1")],
                "my-conversation-notes.zip": b"not actually a zip",
            },
        )

        result = inspect_archive(path, ResourceLimits())

        self.assertEqual(result.status, InspectStatus.READY)
        self.assertNotIn("INVALID_NESTED_ZIP", {w.code for w in result.warnings})

    def test_recognized_nested_bundle_invalid_zip_blocks(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {"conversation-part-1.zip": b"not actually a zip"},
        )

        result = inspect_archive(path, ResourceLimits())

        self.assertEqual(result.status, InspectStatus.BLOCKED)
        self.assertIn("INVALID_NESTED_ZIP", {w.code for w in result.warnings})

    def test_archive_entry_count_limit_blocks(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {
                "conversations.json": [make_conversation("c1")],
                "irrelevant.txt": b"x",
            },
        )
        result = inspect_archive(path, ResourceLimits(max_archive_entries=1))
        self.assertEqual(result.status, InspectStatus.BLOCKED)
        self.assertIn("ARCHIVE_ENTRY_LIMIT", {w.code for w in result.warnings})

    def test_relevant_uncompressed_budget_ignores_irrelevant_assets(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {
                "conversations.json": [make_conversation("c1")],
                "large-irrelevant.bin": b"z" * 20_000,
            },
        )
        result = inspect_archive(
            path,
            ResourceLimits(max_relevant_uncompressed_bytes=4096),
        )
        self.assertNotEqual(result.status, InspectStatus.BLOCKED)

    def test_relevant_uncompressed_budget_blocks_conversation_data(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {"conversations.json": [make_conversation("c1", text="x" * 4000)]},
        )
        result = inspect_archive(
            path,
            ResourceLimits(max_relevant_uncompressed_bytes=512),
        )
        self.assertEqual(result.status, InspectStatus.BLOCKED)
        self.assertIn("RELEVANT_SIZE_LIMIT", {w.code for w in result.warnings})

    def test_nested_spool_limit_blocks_before_nested_parse(self):
        from tests.helpers import write_nested_export_zip

        path = write_nested_export_zip(
            self.tmp / "export.zip",
            nested_member_name="conversation-part-1.zip",
            nested_members={"conversations.json": [make_conversation("c1", text="x" * 1000)]},
        )
        result = inspect_archive(path, ResourceLimits(max_nested_spool_bytes=64))
        self.assertEqual(result.status, InspectStatus.BLOCKED)
        self.assertIn("NESTED_SPOOL_LIMIT", {w.code for w in result.warnings})

    def test_nested_depth_limit_blocks(self):
        import zipfile
        from io import BytesIO

        inner = BytesIO()
        with zipfile.ZipFile(inner, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr(
                "conversations.json",
                __import__("json").dumps([make_conversation("c1")]).encode("utf-8"),
            )
        middle = BytesIO()
        with zipfile.ZipFile(middle, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("conversation-part-2.zip", inner.getvalue())
        path = write_export_zip(
            self.tmp / "export.zip",
            {"conversation-part-1.zip": middle.getvalue()},
        )
        result = inspect_archive(path, ResourceLimits(max_nested_depth=1))
        self.assertEqual(result.status, InspectStatus.BLOCKED)
        self.assertIn("NESTED_DEPTH_LIMIT", {w.code for w in result.warnings})

    def test_compression_ratio_warning_and_block_apply_to_relevant_members(self):
        path = write_export_zip(
            self.tmp / "export.zip",
            {"conversations.json": [make_conversation("c1", text="x" * 5000)]},
        )
        warning = inspect_archive(
            path,
            ResourceLimits(
                compression_ratio_min_bytes=1,
                compression_ratio_warn=2.0,
                compression_ratio_block=1000.0,
            ),
        )
        self.assertEqual(warning.status, InspectStatus.READY_WITH_WARNINGS)
        self.assertIn("COMPRESSION_RATIO_WARNING", {w.code for w in warning.warnings})

        blocked = inspect_archive(
            path,
            ResourceLimits(
                compression_ratio_min_bytes=1,
                compression_ratio_warn=1.1,
                compression_ratio_block=2.0,
            ),
        )
        self.assertEqual(blocked.status, InspectStatus.BLOCKED)
        self.assertIn("COMPRESSION_RATIO_BLOCK", {w.code for w in blocked.warnings})

    def test_unsafe_member_paths_are_blocked_without_extraction(self):
        outside = self.tmp.parent / "escaped-history-miner-test.json"
        outside.unlink(missing_ok=True)
        path = write_export_zip(
            self.tmp / "export.zip",
            {"../conversations.json": [make_conversation("c1")]},
        )
        result = inspect_archive(path, ResourceLimits())
        self.assertEqual(result.status, InspectStatus.BLOCKED)
        self.assertIn("UNSAFE_ARCHIVE_PATH", {w.code for w in result.warnings})
        self.assertFalse(outside.exists())
