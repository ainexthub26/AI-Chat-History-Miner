from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

PARSER_VERSION = "0.1.0"
SCHEMA_VERSION = 1
NORMALIZATION_VERSION = 1
ANALYSIS_VERSION = 1
APPLICATION_ID = 1213027889


class InspectStatus(str, Enum):
    READY = "READY"
    READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
    BLOCKED = "BLOCKED"


class EvidenceClass(str, Enum):
    USER_AUTHORED = "user-authored"
    ASSISTANT_VISIBLE = "assistant-visible"
    SYSTEM_CONTEXT = "system-context"
    USER_CONTEXT = "user-context"
    TOOL_EVENT = "tool-event"
    INTERNAL_MODEL_CONTENT = "internal-model-content"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ResourceLimits:
    max_archive_entries: int = 100_000
    max_nested_depth: int = 2
    max_relevant_uncompressed_bytes: int = 16 * 1024**3
    max_conversation_bytes: int = 64 * 1024**2
    max_nested_spool_bytes: int = 8 * 1024**3
    compression_ratio_warn: float = 200.0
    compression_ratio_block: float = 1000.0
    compression_ratio_min_bytes: int = 64 * 1024**2


@dataclass(frozen=True, slots=True)
class WarningRecord:
    code: str
    severity: str
    message: str
    source: str | None = None


@dataclass(frozen=True, slots=True)
class SourceMemberRef:
    logical_name: str
    nested_path: str
    member_size: int
    compressed_size: int | None = None
    entry_path: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class ConversationPayload:
    raw: dict[str, Any]
    source: SourceMemberRef
    record_index: int


@dataclass(frozen=True, slots=True)
class TextExtraction:
    text: str | None
    status: str
    warnings: tuple[WarningRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class ParsedMessage:
    conversation_id: str
    node_id: str
    message_id: str | None
    parent_id: str | None
    evidence_class: EvidenceClass
    content_type: str | None
    text: str | None
    raw: dict[str, Any]
    is_active_path: bool = False
    create_time_utc: datetime | None = None
    update_time_utc: datetime | None = None
    tool_name: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedConversation:
    conversation_id: str
    title: str | None
    current_node: str | None
    raw: dict[str, Any]
    source: SourceMemberRef
    record_index: int
    create_time_utc: datetime | None = None
    update_time_utc: datetime | None = None
    active_path_status: str = "unresolved"
    active_node_ids: tuple[str, ...] = ()
    messages: tuple[ParsedMessage, ...] = ()
    warnings: tuple[WarningRecord, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
