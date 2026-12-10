from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any


def make_message(
    message_id: str,
    *,
    role: str = "user",
    text: str = "hello",
    content_type: str = "text",
) -> dict[str, Any]:
    return {
        "id": message_id,
        "author": {"role": role},
        "content": {"content_type": content_type, "parts": [text]},
    }


def make_conversation(
    conversation_id: str,
    *,
    title: str | None = None,
    text: str = "hello",
) -> dict[str, Any]:
    node_id = f"{conversation_id}-node-1"
    return {
        "id": conversation_id,
        "title": title or f"Conversation {conversation_id}",
        "current_node": node_id,
        "mapping": {
            node_id: {
                "id": node_id,
                "parent": None,
                "children": [],
                "message": make_message(f"{conversation_id}-message-1", text=text),
            }
        },
    }


def _member_bytes(value: Any) -> bytes:
    if isinstance(value, bytes):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def write_export_zip(path: Path, members: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(members):
            archive.writestr(name, _member_bytes(members[name]))
    return path


def write_nested_export_zip(
    path: Path,
    *,
    nested_member_name: str,
    nested_members: dict[str, Any],
) -> Path:
    nested_path = path.with_suffix(".nested.tmp.zip")
    write_export_zip(nested_path, nested_members)
    try:
        return write_export_zip(path, {nested_member_name: nested_path.read_bytes()})
    finally:
        nested_path.unlink(missing_ok=True)
