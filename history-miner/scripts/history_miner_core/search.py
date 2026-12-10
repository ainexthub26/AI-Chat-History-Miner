from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass

from .database import get_meta, set_meta
from .privacy import redact_for_display

_TOKEN_RE = re.compile(r"[\w]+(?:[-_.][\w]+)*", re.UNICODE)
_SEARCHABLE_VISIBLE = ("user-authored", "assistant-visible")


@dataclass(frozen=True, slots=True)
class SearchIndexResult:
    state: str
    backend: str


@dataclass(frozen=True, slots=True)
class SearchHit:
    message_version_id: int
    conversation_id: str
    node_id: str
    evidence_class: str
    snippet: str


@dataclass(frozen=True, slots=True)
class SearchResult:
    backend: str
    index_state: str
    hits: tuple[SearchHit, ...]


def tokenize_search_text(text: str) -> tuple[str, ...]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return tuple(match.group(0) for match in _TOKEN_RE.finditer(normalized))


def _ordered_phrase_match(candidate: str, query_tokens: tuple[str, ...]) -> bool:
    if not query_tokens:
        return False
    candidate_tokens = tokenize_search_text(candidate)
    width = len(query_tokens)
    if width > len(candidate_tokens):
        return False
    return any(
        candidate_tokens[start : start + width] == query_tokens
        for start in range(len(candidate_tokens) - width + 1)
    )


def fts5_available(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()
        if row is not None and int(row[0]) == 1:
            return True
        conn.execute("CREATE VIRTUAL TABLE temp.__hm_fts_probe USING fts5(text)")
        conn.execute("DROP TABLE temp.__hm_fts_probe")
        return True
    except sqlite3.Error:
        return False


def _fts_table_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_search_fts'"
    ).fetchone()
    return row is not None


def _create_fts_table(conn: sqlite3.Connection) -> None:
    try:
        conn.execute(
            """
            CREATE VIRTUAL TABLE history_search_fts USING fts5(
                message_version_id UNINDEXED,
                text,
                tokenize = "unicode61 remove_diacritics 0 tokenchars '-_.'"
            )
            """
        )
    except sqlite3.OperationalError as exc:
        lowered = str(exc).casefold()
        if "token" not in lowered and "parse" not in lowered:
            raise
        conn.execute(
            """
            CREATE VIRTUAL TABLE history_search_fts USING fts5(
                message_version_id UNINDEXED,
                text,
                tokenize = "unicode61 remove_diacritics 0"
            )
            """
        )


def refresh_search_index(conn: sqlite3.Connection, *, reuse_current: bool = False) -> SearchIndexResult:
    if not fts5_available(conn):
        return SearchIndexResult(state="UNAVAILABLE", backend="python")
    if conn.in_transaction:
        raise RuntimeError("refresh_search_index requires its own transaction")

    evidence_revision = int(get_meta(conn, "evidence_revision") or "0")
    if reuse_current and get_meta(conn, "search_index_revision") == str(evidence_revision) and _fts_table_exists(conn):
        return SearchIndexResult(state="CURRENT", backend="fts5")
    active_normalization = int(get_meta(conn, "active_normalization_version") or "0")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DROP TABLE IF EXISTS history_search_fts")
        _create_fts_table(conn)
        rows = conn.execute(
            """
            SELECT message_version_id, text
            FROM message_versions
            WHERE normalization_version = ? AND text IS NOT NULL
            ORDER BY message_version_id
            """,
            (active_normalization,),
        ).fetchall()
        for row in rows:
            conn.execute(
                "INSERT INTO history_search_fts(rowid, message_version_id, text) VALUES (?, ?, ?)",
                (int(row["message_version_id"]), str(row["message_version_id"]), row["text"]),
            )
        set_meta(conn, "search_index_revision", str(evidence_revision))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return SearchIndexResult(state="CURRENT", backend="fts5")


def _scope_rows(conn: sqlite3.Connection, scope: str) -> list[sqlite3.Row]:
    if scope in {"user", "assistant", "visible"}:
        if scope == "user":
            classes = ("user-authored",)
        elif scope == "assistant":
            classes = ("assistant-visible",)
        else:
            classes = _SEARCHABLE_VISIBLE
        placeholders = ",".join("?" for _ in classes)
        return conn.execute(
            f"""
            SELECT mv.message_version_id, mv.conversation_id, mv.node_id,
                   m.evidence_class, mv.text
            FROM messages m
            JOIN message_versions mv
              ON mv.message_version_id = m.preferred_message_version_id
            WHERE m.is_active_path = 1
              AND m.evidence_class IN ({placeholders})
              AND mv.text IS NOT NULL
            ORDER BY mv.conversation_id, mv.node_id, mv.message_version_id
            """,
            classes,
        ).fetchall()
    if scope == "all":
        active_normalization = int(get_meta(conn, "active_normalization_version") or "0")
        return conn.execute(
            """
            SELECT DISTINCT mv.message_version_id, mv.conversation_id, mv.node_id,
                   mv.evidence_class, mv.text
            FROM message_versions mv
            JOIN message_observations mo
              ON mo.message_version_id = mv.message_version_id
            WHERE mv.normalization_version = ?
              AND mo.normalization_version = ?
              AND mv.text IS NOT NULL
            ORDER BY mv.conversation_id, mv.node_id, mv.message_version_id
            """,
            (active_normalization, active_normalization),
        ).fetchall()
    raise ValueError("scope must be one of: user, assistant, visible, all")


def _fts_candidates(conn: sqlite3.Connection, tokens: tuple[str, ...]) -> set[int]:
    if not tokens:
        return set()
    expression = " AND ".join(f'"{token}"' for token in tokens)
    rows = conn.execute(
        "SELECT message_version_id FROM history_search_fts WHERE history_search_fts MATCH ?",
        (expression,),
    ).fetchall()
    return {int(row[0]) for row in rows}


def _index_state(conn: sqlite3.Connection) -> str:
    if not fts5_available(conn):
        return "UNAVAILABLE"
    evidence_revision = get_meta(conn, "evidence_revision") or "0"
    index_revision = get_meta(conn, "search_index_revision") or "0"
    if evidence_revision != index_revision or not _fts_table_exists(conn):
        return "STALE"
    return "CURRENT"


def search_messages(
    conn: sqlite3.Connection,
    query: str,
    scope: str = "user",
    limit: int = 50,
) -> SearchResult:
    if limit <= 0:
        raise ValueError("limit must be positive")
    tokens = tokenize_search_text(query)
    rows = _scope_rows(conn, scope)
    state = _index_state(conn)
    backend = "python"
    candidate_ids: set[int] | None = None

    if state == "CURRENT" and tokens:
        try:
            candidate_ids = _fts_candidates(conn, tokens)
            backend = "fts5"
        except sqlite3.Error:
            state = "STALE"
            candidate_ids = None
            backend = "python"

    hits: list[SearchHit] = []
    for row in rows:
        message_version_id = int(row["message_version_id"])
        if candidate_ids is not None and message_version_id not in candidate_ids:
            continue
        text = str(row["text"])
        if not _ordered_phrase_match(text, tokens):
            continue
        snippet = redact_for_display(text)
        if len(snippet) > 320:
            snippet = snippet[:317] + "..."
        hits.append(
            SearchHit(
                message_version_id=message_version_id,
                conversation_id=str(row["conversation_id"]),
                node_id=str(row["node_id"]),
                evidence_class=str(row["evidence_class"]),
                snippet=snippet,
            )
        )
        if len(hits) >= limit:
            break

    return SearchResult(backend=backend, index_state=state, hits=tuple(hits))
