from __future__ import annotations

import math
import unittest
from datetime import datetime, timezone

from history_miner_core.models import (
    ANALYSIS_VERSION,
    APPLICATION_ID,
    NORMALIZATION_VERSION,
    PARSER_VERSION,
    SCHEMA_VERSION,
    EvidenceClass,
    InspectStatus,
    ResourceLimits,
    SourceMemberRef,
)
from history_miner_core.parser import (
    classify_evidence,
    extract_message_text,
    parse_conversation,
    parse_source_timestamp,
)
from tests.helpers import make_message


class PublicContractTests(unittest.TestCase):
    def test_versions_and_wire_values_are_stable(self):
        self.assertEqual(PARSER_VERSION, "0.1.0")
        self.assertEqual(SCHEMA_VERSION, 1)
        self.assertEqual(NORMALIZATION_VERSION, 1)
        self.assertEqual(ANALYSIS_VERSION, 1)
        self.assertEqual(APPLICATION_ID, 1213027889)
        self.assertEqual(InspectStatus.READY.value, "READY")
        self.assertEqual(InspectStatus.READY_WITH_WARNINGS.value, "READY_WITH_WARNINGS")
        self.assertEqual(InspectStatus.BLOCKED.value, "BLOCKED")
        self.assertEqual(EvidenceClass.USER_AUTHORED.value, "user-authored")
        self.assertEqual(EvidenceClass.USER_CONTEXT.value, "user-context")
        self.assertEqual(EvidenceClass.INTERNAL_MODEL_CONTENT.value, "internal-model-content")

    def test_resource_limits_match_r4_defaults(self):
        limits = ResourceLimits()
        self.assertEqual(limits.max_archive_entries, 100_000)
        self.assertEqual(limits.max_nested_depth, 2)
        self.assertEqual(limits.max_relevant_uncompressed_bytes, 16 * 1024**3)
        self.assertEqual(limits.max_conversation_bytes, 64 * 1024**2)
        self.assertEqual(limits.max_nested_spool_bytes, 8 * 1024**3)
        self.assertEqual(limits.compression_ratio_warn, 200.0)
        self.assertEqual(limits.compression_ratio_block, 1000.0)
        self.assertEqual(limits.compression_ratio_min_bytes, 64 * 1024**2)


class EvidenceClassificationTests(unittest.TestCase):
    def test_explicit_supported_roles_and_content_map_to_evidence_classes(self):
        cases = (
            (make_message("u", role="user", content_type="text"), EvidenceClass.USER_AUTHORED),
            (make_message("a", role="assistant", content_type="text"), EvidenceClass.ASSISTANT_VISIBLE),
            (make_message("s", role="system", content_type="text"), EvidenceClass.SYSTEM_CONTEXT),
            (make_message("t", role="tool", content_type="tool_result"), EvidenceClass.TOOL_EVENT),
        )
        for message, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(classify_evidence(message), expected)

    def test_user_editable_context_is_not_user_authored(self):
        message = make_message(
            "context",
            role="user",
            content_type="user_editable_context",
            text="injected profile context",
        )
        self.assertEqual(classify_evidence(message), EvidenceClass.USER_CONTEXT)

    def test_unknown_user_role_content_stays_unknown(self):
        message = make_message("u", role="user", content_type="future_new_type")
        self.assertEqual(classify_evidence(message), EvidenceClass.UNKNOWN)

    def test_internal_reasoning_is_not_searchable_text(self):
        message = make_message(
            "reasoning",
            role="assistant",
            content_type="reasoning",
            text="private reasoning text",
        )
        self.assertEqual(classify_evidence(message), EvidenceClass.INTERNAL_MODEL_CONTENT)
        extraction = extract_message_text(message)
        self.assertIsNone(extraction.text)
        self.assertEqual(extraction.status, "excluded-internal")

    def test_unknown_object_content_is_not_stringified(self):
        message = {
            "id": "future",
            "author": {"role": "user"},
            "content": {
                "content_type": "future_new_type",
                "parts": [{"secret": "must-not-be-stringified"}],
            },
        }
        extraction = extract_message_text(message)
        self.assertIsNone(extraction.text)
        self.assertEqual(extraction.status, "unsupported")
        self.assertNotIn(
            "must-not-be-stringified",
            " ".join(w.message for w in extraction.warnings),
        )

    def test_visible_unicode_markdown_code_and_identifiers_round_trip_exactly(self):
        text = "Srpski čćžšđ | Ћирилица | 😀 | **bold** | `x=1` | Qwen3.5-9B WAN2.2"
        message = make_message("u", role="user", content_type="text", text=text)
        extraction = extract_message_text(message)
        self.assertEqual(extraction.status, "ok")
        self.assertEqual(extraction.text, text)


class ConversationParserTests(unittest.TestCase):
    def test_parse_conversation_preserves_alternative_nodes_and_marks_active_path(self):
        raw = {
            "id": "c1",
            "title": "Branch test",
            "current_node": "active",
            "mapping": {
                "root": {
                    "id": "root",
                    "parent": None,
                    "message": make_message("m-root", role="user", text="root"),
                },
                "active": {
                    "id": "active",
                    "parent": "root",
                    "message": make_message("m-active", role="assistant", text="active"),
                },
                "alternate": {
                    "id": "alternate",
                    "parent": "root",
                    "message": make_message("m-alt", role="assistant", text="alternate"),
                },
            },
        }
        source = SourceMemberRef(
            logical_name="conversations.json",
            nested_path="",
            member_size=123,
            entry_path=(0,),
        )

        parsed = parse_conversation(raw, source)

        self.assertEqual(parsed.conversation_id, "c1")
        self.assertEqual(parsed.active_path_status, "resolved")
        self.assertEqual(parsed.active_node_ids, ("root", "active"))
        by_node = {message.node_id: message for message in parsed.messages}
        self.assertTrue(by_node["root"].is_active_path)
        self.assertTrue(by_node["active"].is_active_path)
        self.assertFalse(by_node["alternate"].is_active_path)
        self.assertEqual(by_node["alternate"].text, "alternate")


    def test_parse_conversation_normalizes_timestamps_and_warns_invalid(self):
        raw = {
            "id": "c-time",
            "title": "Time",
            "current_node": None,
            "create_time": "2026-09-20T18:00:00+02:00",
            "update_time": "NaN",
            "mapping": {},
        }
        source = SourceMemberRef(
            logical_name="conversations.json",
            nested_path="",
            member_size=123,
            entry_path=(0,),
        )

        parsed = parse_conversation(raw, source)

        self.assertEqual(
            parsed.create_time_utc,
            datetime(2026, 9, 20, 16, 0, tzinfo=timezone.utc),
        )
        self.assertIsNone(parsed.update_time_utc)
        self.assertIn(
            "INVALID_CONVERSATION_TIMESTAMP",
            {warning.code for warning in parsed.warnings},
        )


class TimestampTests(unittest.TestCase):
    def test_valid_numeric_and_offset_string_timestamps_normalize_to_utc(self):
        numeric = parse_source_timestamp(1_800_000_000)
        offset = parse_source_timestamp("2026-09-20T18:00:00+02:00")

        self.assertEqual(numeric.tzinfo, timezone.utc)
        self.assertEqual(offset, datetime(2026, 9, 20, 16, 0, tzinfo=timezone.utc))

    def test_non_finite_or_implausible_timestamps_are_invalid(self):
        invalid_values = (
            math.nan,
            math.inf,
            -math.inf,
            "NaN",
            "Infinity",
            "1999-12-31T23:59:59+00:00",
            "2200-01-01T00:00:00+00:00",
            "2026-09-20T18:00:00",
            True,
        )
        for value in invalid_values:
            with self.subTest(value=value):
                self.assertIsNone(parse_source_timestamp(value))


if __name__ == "__main__":
    unittest.main()
