from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .graph import resolve_active_path
from .models import (
    EvidenceClass,
    ParsedConversation,
    ParsedMessage,
    SourceMemberRef,
    TextExtraction,
    WarningRecord,
)

_VISIBLE_TEXT_TYPES = {"text", "multimodal_text"}
_USER_CONTEXT_TYPES = {"user_editable_context"}
_INTERNAL_TYPES = {"reasoning", "thoughts", "analysis"}
_TOOL_TYPES = {"tool_call", "tool_result"}
_MIN_TIMESTAMP = datetime(2000, 1, 1, tzinfo=timezone.utc)
_MAX_TIMESTAMP = datetime(2200, 1, 1, tzinfo=timezone.utc)


def _content_type(message: dict[str, Any]) -> str | None:
    content = message.get("content")
    if not isinstance(content, dict):
        return None
    value = content.get("content_type")
    return value if isinstance(value, str) else None


def classify_evidence(message: dict[str, Any]) -> EvidenceClass:
    author = message.get("author")
    role = author.get("role") if isinstance(author, dict) else None
    content_type = _content_type(message)

    if content_type in _INTERNAL_TYPES:
        return EvidenceClass.INTERNAL_MODEL_CONTENT
    if content_type in _USER_CONTEXT_TYPES:
        return EvidenceClass.USER_CONTEXT
    if role == "tool" or content_type in _TOOL_TYPES:
        return EvidenceClass.TOOL_EVENT
    if role == "system":
        return EvidenceClass.SYSTEM_CONTEXT
    if role == "user" and content_type in _VISIBLE_TEXT_TYPES:
        return EvidenceClass.USER_AUTHORED
    if role == "assistant" and content_type in _VISIBLE_TEXT_TYPES:
        return EvidenceClass.ASSISTANT_VISIBLE
    return EvidenceClass.UNKNOWN


def _visible_parts(content: dict[str, Any], *, multimodal: bool) -> TextExtraction:
    parts = content.get("parts")
    if not isinstance(parts, list):
        return TextExtraction(
            text=None,
            status="unsupported",
            warnings=(
                WarningRecord(
                    "UNSUPPORTED_TEXT_PARTS",
                    "warning",
                    "Supported text content does not contain a supported parts list.",
                ),
            ),
        )

    texts: list[str] = []
    unsupported = False
    for part in parts:
        if isinstance(part, str):
            texts.append(part)
            continue
        if multimodal and isinstance(part, dict):
            part_type = part.get("content_type") or part.get("type")
            text = part.get("text")
            if part_type == "text" and isinstance(text, str):
                texts.append(text)
                continue
        unsupported = True

    if not texts and unsupported:
        return TextExtraction(
            text=None,
            status="unsupported",
            warnings=(
                WarningRecord(
                    "UNSUPPORTED_TEXT_PART",
                    "warning",
                    "Text content contains an unsupported structured part.",
                ),
            ),
        )

    warnings: tuple[WarningRecord, ...] = ()
    status = "ok"
    if unsupported:
        status = "partial"
        warnings = (
            WarningRecord(
                "UNSUPPORTED_TEXT_PART",
                "warning",
                "Some structured content parts were not converted to searchable text.",
            ),
        )
    return TextExtraction(text="\n".join(texts), status=status, warnings=warnings)


def extract_message_text(message: dict[str, Any]) -> TextExtraction:
    content = message.get("content")
    content_type = _content_type(message)
    if content_type in _INTERNAL_TYPES:
        return TextExtraction(text=None, status="excluded-internal")
    if not isinstance(content, dict):
        return TextExtraction(
            text=None,
            status="unsupported",
            warnings=(
                WarningRecord(
                    "UNSUPPORTED_CONTENT",
                    "warning",
                    "Message content is not a supported object.",
                ),
            ),
        )
    if content_type in {"text", "user_editable_context"}:
        return _visible_parts(content, multimodal=False)
    if content_type == "multimodal_text":
        return _visible_parts(content, multimodal=True)
    if content_type in _TOOL_TYPES:
        return TextExtraction(text=None, status="structured-tool")
    return TextExtraction(
        text=None,
        status="unsupported",
        warnings=(
            WarningRecord(
                "UNSUPPORTED_CONTENT_TYPE",
                "warning",
                "Message content type is not supported for searchable text.",
            ),
        ),
    )


def parse_source_timestamp(value: object) -> datetime | None:
    if isinstance(value, bool) or value is None:
        return None

    parsed: datetime | None = None
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return None
        try:
            parsed = datetime.fromtimestamp(number, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
            try:
                parsed = datetime.fromisoformat(normalized)
            except ValueError:
                return None
            if parsed.tzinfo is None:
                return None
            parsed = parsed.astimezone(timezone.utc)
        else:
            if not math.isfinite(number):
                return None
            try:
                parsed = datetime.fromtimestamp(number, tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                return None
    else:
        return None

    if not (_MIN_TIMESTAMP <= parsed < _MAX_TIMESTAMP):
        return None
    return parsed


def parse_conversation(
    raw: dict[str, Any],
    source_ref: SourceMemberRef,
    *,
    record_index: int = 0,
) -> ParsedConversation:
    conversation_id = raw.get("id")
    if not isinstance(conversation_id, str) or not conversation_id:
        raise ValueError("conversation id must be a non-empty string")

    mapping = raw.get("mapping")
    if not isinstance(mapping, dict):
        raise ValueError("conversation mapping must be an object")

    current_node = raw.get("current_node")
    if not isinstance(current_node, str):
        current_node = None
    graph = resolve_active_path(mapping, current_node)
    active_nodes = set(graph.active_node_ids)
    warnings = list(graph.warnings)

    create_time = parse_source_timestamp(raw.get("create_time"))
    update_time = parse_source_timestamp(raw.get("update_time"))
    for field_name, raw_value, parsed in (
        ("create_time", raw.get("create_time"), create_time),
        ("update_time", raw.get("update_time"), update_time),
    ):
        if raw_value is not None and parsed is None:
            warnings.append(
                WarningRecord(
                    "INVALID_CONVERSATION_TIMESTAMP",
                    "warning",
                    f"Conversation {field_name} is invalid for chronology.",
                    source=conversation_id,
                )
            )

    parsed_messages: list[ParsedMessage] = []
    for node_id, node in mapping.items():
        if not isinstance(node_id, str) or not isinstance(node, dict):
            continue
        message = node.get("message")
        if not isinstance(message, dict):
            continue
        extraction = extract_message_text(message)
        warnings.extend(extraction.warnings)
        message_id = message.get("id")
        if not isinstance(message_id, str):
            message_id = None
        parent = node.get("parent")
        parent_id = parent if isinstance(parent, str) else None
        message_create_time = parse_source_timestamp(message.get("create_time"))
        message_update_time = parse_source_timestamp(message.get("update_time"))
        for field_name, raw_value, parsed in (
            ("create_time", message.get("create_time"), message_create_time),
            ("update_time", message.get("update_time"), message_update_time),
        ):
            if raw_value is not None and parsed is None:
                warnings.append(
                    WarningRecord(
                        "INVALID_MESSAGE_TIMESTAMP",
                        "warning",
                        f"Message {field_name} is invalid for chronology.",
                        source=f"{conversation_id}:{node_id}",
                    )
                )

        author = message.get("author")
        author_name = author.get("name") if isinstance(author, dict) else None
        tool_name = None
        if classify_evidence(message) is EvidenceClass.TOOL_EVENT:
            if isinstance(author_name, str) and 0 < len(author_name) <= 256:
                tool_name = author_name

        parsed_messages.append(
            ParsedMessage(
                conversation_id=conversation_id,
                node_id=node_id,
                message_id=message_id,
                parent_id=parent_id,
                evidence_class=classify_evidence(message),
                content_type=_content_type(message),
                text=extraction.text,
                raw=message,
                is_active_path=node_id in active_nodes,
                create_time_utc=message_create_time,
                update_time_utc=message_update_time,
                tool_name=tool_name,
            )
        )

    title = raw.get("title")
    if not isinstance(title, str):
        title = None

    return ParsedConversation(
        conversation_id=conversation_id,
        title=title,
        current_node=current_node,
        raw=raw,
        source=source_ref,
        record_index=record_index,
        create_time_utc=create_time,
        update_time_utc=update_time,
        active_path_status=graph.status,
        active_node_ids=graph.active_node_ids,
        messages=tuple(parsed_messages),
        warnings=tuple(warnings),
    )
