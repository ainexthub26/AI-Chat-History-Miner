from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections import defaultdict
from dataclasses import dataclass

from .models import ANALYSIS_VERSION
from .privacy import redact_for_display, remove_secret_spans_for_derivation, scan_text

_TOKEN_RE = re.compile(r"[\w]+(?:[-_.][\w]+)*", re.UNICODE)
_PROJECT_MARKER_RE = re.compile(
    r"(?im)\b(?:project|projekat)\s*:\s*([^\r\n;]+)"
)


@dataclass(frozen=True, slots=True)
class AnalysisToken:
    normalized: str
    display: str
    kind: str


@dataclass(frozen=True, slots=True)
class TermRow:
    normalized_term: str
    display_form: str
    kind: str
    message_count: int
    conversation_count: int
    first_observed_utc: str | None
    last_observed_utc: str | None


@dataclass(frozen=True, slots=True)
class ProjectCandidate:
    normalized_label: str
    display_label: str
    confidence: str
    basis: str
    conversation_count: int


@dataclass(frozen=True, slots=True)
class ToolEventRow:
    tool_name: str
    conversation_id: str
    node_id: str
    content_type: str | None
    basis: str = "structured-export-event"


@dataclass(frozen=True, slots=True)
class ActivityDay:
    date_utc: str
    user_message_count: int
    conversation_count: int
    character_count: int


def _normalize_label(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def tokenize_for_analysis(text: str) -> list[AnalysisToken]:
    tokens: list[AnalysisToken] = []
    for match in _TOKEN_RE.finditer(text):
        display = match.group(0)
        normalized = unicodedata.normalize("NFKC", display).casefold()
        has_letter = any(character.isalpha() for character in display)
        has_digit = any(character.isdigit() for character in display)
        kind = (
            "technical_identifier"
            if any(character in "-_." for character in display)
            or (has_letter and has_digit)
            else "word"
        )
        tokens.append(AnalysisToken(normalized=normalized, display=display, kind=kind))
    return tokens


def _latest_user_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT mv.message_version_id, mv.conversation_id, mv.node_id, mv.text,
               mv.create_time_utc, mv.update_time_utc, c.title
        FROM messages m
        JOIN message_versions mv
          ON mv.message_version_id = m.preferred_message_version_id
        JOIN conversations c
          ON c.conversation_id = m.conversation_id
        WHERE c.latest_seen_status = 'resolved'
          AND m.is_active_path = 1
          AND m.evidence_class = 'user-authored'
          AND mv.text IS NOT NULL
        ORDER BY mv.conversation_id, mv.node_id, mv.message_version_id
        """
    ).fetchall()


def build_term_frequency(conn: sqlite3.Connection) -> list[TermRow]:
    aggregates: dict[str, dict[str, object]] = {}
    for row in _latest_user_rows(conn):
        text = remove_secret_spans_for_derivation(str(row["text"]))
        message_id = int(row["message_version_id"])
        conversation_id = str(row["conversation_id"])
        observed = row["create_time_utc"] or row["update_time_utc"]
        for token in tokenize_for_analysis(text):
            state = aggregates.setdefault(
                token.normalized,
                {
                    "displays": set(),
                    "kinds": set(),
                    "messages": set(),
                    "conversations": set(),
                    "times": set(),
                },
            )
            state["displays"].add(token.display)  # type: ignore[union-attr]
            state["kinds"].add(token.kind)  # type: ignore[union-attr]
            state["messages"].add(message_id)  # type: ignore[union-attr]
            state["conversations"].add(conversation_id)  # type: ignore[union-attr]
            if observed is not None:
                state["times"].add(str(observed))  # type: ignore[union-attr]

    result: list[TermRow] = []
    for normalized in sorted(aggregates):
        state = aggregates[normalized]
        displays = sorted(state["displays"])  # type: ignore[arg-type]
        kinds = set(state["kinds"])  # type: ignore[arg-type]
        times = sorted(state["times"])  # type: ignore[arg-type]
        kind = "technical_identifier" if "technical_identifier" in kinds else "word"
        result.append(
            TermRow(
                normalized_term=normalized,
                display_form=displays[0],
                kind=kind,
                message_count=len(state["messages"]),  # type: ignore[arg-type]
                conversation_count=len(state["conversations"]),  # type: ignore[arg-type]
                first_observed_utc=times[0] if times else None,
                last_observed_utc=times[-1] if times else None,
            )
        )
    return result


def _safe_project_surface(value: str) -> str:
    cleaned = " ".join(value.split()).strip(" \t:,-")
    return redact_for_display(cleaned)


def build_project_candidates(conn: sqlite3.Connection) -> list[ProjectCandidate]:
    rows = _latest_user_rows(conn)
    marker_evidence: dict[str, dict[str, set[str]]] = {}
    technical_by_conversation: dict[str, set[str]] = defaultdict(set)
    title_by_conversation: dict[str, str] = {}
    title_surface_by_conversation: dict[str, str] = {}

    for row in rows:
        conversation_id = str(row["conversation_id"])
        derivation_text = remove_secret_spans_for_derivation(str(row["text"]))
        for token in tokenize_for_analysis(derivation_text):
            if token.kind == "technical_identifier":
                technical_by_conversation[conversation_id].add(token.normalized)

        title = row["title"]
        if isinstance(title, str) and title.strip():
            safe_title = redact_for_display(title)
            normalized_title = _normalize_label(safe_title)
            if normalized_title:
                title_by_conversation[conversation_id] = normalized_title
                title_surface_by_conversation[conversation_id] = safe_title

        for match in _PROJECT_MARKER_RE.finditer(derivation_text):
            surface = _safe_project_surface(match.group(1))
            normalized = _normalize_label(surface)
            if not normalized:
                continue
            state = marker_evidence.setdefault(
                normalized,
                {"conversations": set(), "surfaces": set()},
            )
            state["conversations"].add(conversation_id)
            state["surfaces"].add(surface)

    candidates: dict[str, ProjectCandidate] = {}
    for normalized, state in marker_evidence.items():
        conversations = state["conversations"]
        if len(conversations) < 2:
            continue
        surfaces = sorted(state["surfaces"])
        candidates[normalized] = ProjectCandidate(
            normalized_label=normalized,
            display_label=surfaces[0],
            confidence="MEDIUM",
            basis="explicit project/projekat marker in at least two conversations",
            conversation_count=len(conversations),
        )

    conversations_by_title: dict[str, set[str]] = defaultdict(set)
    surfaces_by_title: dict[str, set[str]] = defaultdict(set)
    for conversation_id, normalized_title in title_by_conversation.items():
        conversations_by_title[normalized_title].add(conversation_id)
        surfaces_by_title[normalized_title].add(title_surface_by_conversation[conversation_id])

    for normalized_title, conversations in conversations_by_title.items():
        if len(conversations) < 2 or normalized_title in candidates:
            continue
        shared_identifiers: set[str] | None = None
        for conversation_id in sorted(conversations):
            values = technical_by_conversation.get(conversation_id, set())
            shared_identifiers = set(values) if shared_identifiers is None else shared_identifiers & values
        if not shared_identifiers:
            continue
        surfaces = sorted(surfaces_by_title[normalized_title])
        candidates[normalized_title] = ProjectCandidate(
            normalized_label=normalized_title,
            display_label=surfaces[0],
            confidence="LOW",
            basis="repeated title with shared technical identifier in user-authored evidence",
            conversation_count=len(conversations),
        )

    confidence_order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    return sorted(
        candidates.values(),
        key=lambda row: (confidence_order[row.confidence], row.normalized_label),
    )


def build_tool_events(conn: sqlite3.Connection) -> list[ToolEventRow]:
    rows = conn.execute(
        """
        SELECT mv.conversation_id, mv.node_id, mv.content_type, mv.tool_name
        FROM messages m
        JOIN message_versions mv
          ON mv.message_version_id = m.preferred_message_version_id
        JOIN conversations c ON c.conversation_id = m.conversation_id
        WHERE c.latest_seen_status = 'resolved'
          AND m.is_active_path = 1
          AND m.evidence_class = 'tool-event'
        ORDER BY mv.conversation_id, mv.node_id, mv.message_version_id
        """
    ).fetchall()
    result: list[ToolEventRow] = []
    for row in rows:
        raw_name = row["tool_name"] if isinstance(row["tool_name"], str) else None
        tool_name = redact_for_display(raw_name) if raw_name else "tool-event"
        result.append(
            ToolEventRow(
                tool_name=tool_name,
                conversation_id=str(row["conversation_id"]),
                node_id=str(row["node_id"]),
                content_type=str(row["content_type"]) if row["content_type"] is not None else None,
            )
        )
    return result


def build_activity_timeline(conn: sqlite3.Connection) -> list[ActivityDay]:
    days: dict[str, dict[str, object]] = {}
    for row in _latest_user_rows(conn):
        timestamp = row["create_time_utc"]
        if not isinstance(timestamp, str) or len(timestamp) < 10:
            continue
        date_utc = timestamp[:10]
        state = days.setdefault(
            date_utc,
            {"messages": 0, "conversations": set(), "characters": 0},
        )
        state["messages"] = int(state["messages"]) + 1
        state["conversations"].add(str(row["conversation_id"]))  # type: ignore[union-attr]
        state["characters"] = int(state["characters"]) + len(str(row["text"]))

    return [
        ActivityDay(
            date_utc=date_utc,
            user_message_count=int(days[date_utc]["messages"]),
            conversation_count=len(days[date_utc]["conversations"]),  # type: ignore[arg-type]
            character_count=int(days[date_utc]["characters"]),
        )
        for date_utc in sorted(days)
    ]


def build_summary(conn: sqlite3.Connection) -> dict[str, object]:
    user_rows = _latest_user_rows(conn)
    terms = build_term_frequency(conn)
    timeline = build_activity_timeline(conn)
    tools = build_tool_events(conn)
    ambiguity_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM conversations WHERE latest_seen_status = 'ambiguous'"
        ).fetchone()[0]
    )
    privacy_count = sum(len(scan_text(str(row["text"]))) for row in user_rows)
    top_words = [row for row in terms if row.kind == "word"][:20]
    top_identifiers = [row for row in terms if row.kind == "technical_identifier"][:20]
    time_range = {
        "first": timeline[0].date_utc if timeline else None,
        "last": timeline[-1].date_utc if timeline else None,
    }
    return {
        "schema": {"analysis_version": ANALYSIS_VERSION},
        "basis": "latest-seen-active-user-authored",
        "counts": {
            "user_messages": len(user_rows),
            "conversations": len({str(row["conversation_id"]) for row in user_rows}),
        },
        "time_range_utc": time_range,
        "ambiguities": {"conversation_count": ambiguity_count},
        "top_terms": [
            {
                "term": row.display_form,
                "message_count": row.message_count,
                "conversation_count": row.conversation_count,
            }
            for row in top_words
        ],
        "top_technical_identifiers": [
            {
                "term": row.display_form,
                "message_count": row.message_count,
                "conversation_count": row.conversation_count,
            }
            for row in top_identifiers
        ],
        "tool_coverage": {"structured_event_count": len(tools)},
        "privacy_finding_count": privacy_count,
    }
