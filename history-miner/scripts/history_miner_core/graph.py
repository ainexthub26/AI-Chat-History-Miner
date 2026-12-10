from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .models import WarningRecord


@dataclass(frozen=True, slots=True)
class ActivePathResult:
    status: str
    active_node_ids: tuple[str, ...]
    warnings: tuple[WarningRecord, ...] = ()


def _unresolved(code: str, message: str, *, source: str | None = None) -> ActivePathResult:
    return ActivePathResult(
        status="unresolved",
        active_node_ids=(),
        warnings=(WarningRecord(code, "warning", message, source),),
    )


def resolve_active_path(
    mapping: Mapping[str, dict],
    current_node: str | None,
) -> ActivePathResult:
    """Resolve the source-declared active path by walking parent links to root."""
    if not isinstance(current_node, str) or not current_node or current_node not in mapping:
        return _unresolved(
            "GRAPH_CURRENT_NODE_MISSING",
            "Conversation current_node is missing or does not reference a known node.",
            source=current_node if isinstance(current_node, str) else None,
        )

    reverse_path: list[str] = []
    visited: set[str] = set()
    node_id = current_node

    while True:
        if node_id in visited:
            return _unresolved(
                "GRAPH_PARENT_CYCLE",
                "Conversation parent chain contains a cycle.",
                source=node_id,
            )
        visited.add(node_id)

        node = mapping.get(node_id)
        if not isinstance(node, dict):
            return _unresolved(
                "GRAPH_PARENT_MISSING",
                "Conversation parent chain references a missing or invalid node.",
                source=node_id,
            )
        reverse_path.append(node_id)

        parent = node.get("parent")
        if parent is None:
            break
        if not isinstance(parent, str) or parent not in mapping:
            return _unresolved(
                "GRAPH_PARENT_MISSING",
                "Conversation parent chain references a missing parent node.",
                source=str(parent) if parent is not None else None,
            )
        node_id = parent

    return ActivePathResult(
        status="resolved",
        active_node_ids=tuple(reversed(reverse_path)),
    )
