from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import (
    ANALYSIS_VERSION,
    APPLICATION_ID,
    NORMALIZATION_VERSION,
    SCHEMA_VERSION,
    ParsedConversation,
    ParsedMessage,
    SourceMemberRef,
)


class HistoryMinerDatabaseError(RuntimeError):
    """Base class for controlled History Miner database failures."""


class NotHistoryMinerDatabaseError(HistoryMinerDatabaseError):
    """Raised when a non-History-Miner SQLite file is supplied."""


class UnsupportedSchemaError(HistoryMinerDatabaseError):
    """Raised when the database schema is not supported by this build."""


class DatabaseCapabilityError(HistoryMinerDatabaseError):
    """Raised when required SQLite hardening capabilities are unavailable."""


class DatabaseBusyError(HistoryMinerDatabaseError):
    """Raised when a bounded write-lock wait expires."""


def sqlite_readonly_uri(path: Path) -> str:
    resolved = Path(path).expanduser().resolve()
    return f"{resolved.as_uri()}?mode=ro"


def _configure_connection(
    conn: sqlite3.Connection,
    *,
    writable: bool,
    busy_timeout_ms: int,
) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    conn.execute("PRAGMA trusted_schema = OFF")
    trusted = conn.execute("PRAGMA trusted_schema").fetchone()
    if trusted is None or trusted[0] != 0:
        raise DatabaseCapabilityError("SQLite trusted_schema=OFF is required")

    conn.execute("PRAGMA foreign_keys = ON")
    foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()
    if foreign_keys is None or foreign_keys[0] != 1:
        raise DatabaseCapabilityError("SQLite foreign key enforcement is required")

    if not writable:
        conn.execute("PRAGMA query_only = ON")
        query_only = conn.execute("PRAGMA query_only").fetchone()
        if query_only is None or query_only[0] != 1:
            raise DatabaseCapabilityError("SQLite query_only read mode is required")


def _read_identity(conn: sqlite3.Connection) -> tuple[int, int]:
    application_id = int(conn.execute("PRAGMA application_id").fetchone()[0])
    user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    return application_id, user_version


def _verify_existing_identity(conn: sqlite3.Connection) -> None:
    application_id, user_version = _read_identity(conn)
    if application_id != APPLICATION_ID:
        raise NotHistoryMinerDatabaseError(
            "SQLite file is not identified as a History Miner database"
        )
    if user_version != SCHEMA_VERSION:
        raise UnsupportedSchemaError(
            f"History Miner schema {user_version} is not supported by schema {SCHEMA_VERSION}"
        )


def open_history_db(
    path: Path,
    *,
    writable: bool,
    busy_timeout_ms: int = 5000,
) -> sqlite3.Connection:
    path = Path(path).expanduser().resolve()
    if busy_timeout_ms < 0:
        raise ValueError("busy_timeout_ms must be non-negative")

    exists_with_bytes = path.exists() and path.stat().st_size > 0

    if writable and exists_with_bytes:
        probe = sqlite3.connect(sqlite_readonly_uri(path), uri=True)
        try:
            _verify_existing_identity(probe)
        finally:
            probe.close()

    if writable:
        conn = sqlite3.connect(path)
    else:
        conn = sqlite3.connect(sqlite_readonly_uri(path), uri=True)

    try:
        _configure_connection(
            conn,
            writable=writable,
            busy_timeout_ms=busy_timeout_ms,
        )
        if not writable or exists_with_bytes:
            _verify_existing_identity(conn)
        return conn
    except Exception:
        conn.close()
        raise


def _ensure_base_schema(conn: sqlite3.Connection) -> None:
    application_id, user_version = _read_identity(conn)
    if application_id not in (0, APPLICATION_ID):
        raise NotHistoryMinerDatabaseError(
            "SQLite file is not identified as a History Miner database"
        )
    if application_id == APPLICATION_ID and user_version not in (0, SCHEMA_VERSION):
        raise UnsupportedSchemaError(
            f"History Miner schema {user_version} is not supported by schema {SCHEMA_VERSION}"
        )

    conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    defaults = {
        "schema_version": str(SCHEMA_VERSION),
        "active_normalization_version": str(NORMALIZATION_VERSION),
        "analysis_version": str(ANALYSIS_VERSION),
        "evidence_revision": "0",
        "search_index_revision": "0",
    }
    for key, value in defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)",
            (key, value),
        )
    conn.commit()


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row[0])


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO meta(key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def begin_immediate(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        lowered = str(exc).casefold()
        if "locked" in lowered or "busy" in lowered:
            raise DatabaseBusyError("History Miner database is busy") from exc
        raise

# --- Streaming evidence ingest -------------------------------------------------

class IngestConflictError(HistoryMinerDatabaseError):
    """Raised when one source archive presents conflicting canonical evidence."""


@dataclass(frozen=True, slots=True)
class ArchiveIdentity:
    sha256: str
    basename: str
    byte_size: int


@dataclass(frozen=True, slots=True)
class IngestResult:
    evidence: str
    archive_id: int
    normalization_version: int
    evidence_revision: int
    active_paths_backfilled: int = 0


def _canonical_json_bytes(value: Any) -> bytes:
    try:
        serialized = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise IngestConflictError("Source evidence is not canonical JSON data") from exc
    return serialized.encode("utf-8")


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(_canonical_json_bytes(value)).hexdigest()


def _record_fingerprint(message: ParsedMessage, normalization_version: int) -> str:
    return _fingerprint(
        {
            "conversation_id": message.conversation_id,
            "node_id": message.node_id,
            "message_id": message.message_id,
            "parent_id": message.parent_id,
            "evidence_class": message.evidence_class.value,
            "content_type": message.content_type,
            "text": message.text,
            "create_time_utc": _iso_or_none(message.create_time_utc),
            "update_time_utc": _iso_or_none(message.update_time_utc),
            "tool_name": message.tool_name,
            "normalization_version": normalization_version,
        }
    )


def _graph_fingerprint(conversation: ParsedConversation) -> str:
    mapping = conversation.raw.get("mapping")
    graph: dict[str, Any] = {}
    if isinstance(mapping, dict):
        for node_id, node in mapping.items():
            if isinstance(node_id, str) and isinstance(node, dict):
                graph[node_id] = {"parent": node.get("parent")}
    return _fingerprint(
        {
            "current_node": conversation.current_node,
            "nodes": graph,
        }
    )


def _iso_or_none(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _entry_path_text(entry_path: tuple[int, ...]) -> str:
    return "/".join(str(part) for part in entry_path)


def _extraction_status(message: ParsedMessage) -> str:
    if message.text is not None:
        return "ok"
    if message.evidence_class.value == "internal-model-content":
        return "excluded-internal"
    if message.evidence_class.value == "tool-event":
        return "structured-tool"
    return "unsupported"


def _ensure_evidence_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS archives (
            archive_id INTEGER PRIMARY KEY,
            archive_sha256 TEXT NOT NULL UNIQUE,
            basename TEXT NOT NULL,
            byte_size INTEGER NOT NULL CHECK(byte_size >= 0)
        );

        CREATE TABLE IF NOT EXISTS runs (
            run_id INTEGER PRIMARY KEY,
            archive_id INTEGER NOT NULL REFERENCES archives(archive_id) ON DELETE CASCADE,
            normalization_version INTEGER NOT NULL,
            parser_version TEXT NOT NULL,
            status TEXT NOT NULL,
            UNIQUE(archive_id, normalization_version, status)
        );

        CREATE TABLE IF NOT EXISTS archive_members (
            member_id INTEGER PRIMARY KEY,
            archive_id INTEGER NOT NULL REFERENCES archives(archive_id) ON DELETE CASCADE,
            entry_path TEXT NOT NULL,
            logical_name TEXT NOT NULL,
            nested_path TEXT NOT NULL,
            member_size INTEGER NOT NULL CHECK(member_size >= 0),
            compressed_size INTEGER,
            UNIQUE(archive_id, entry_path)
        );

        CREATE TABLE IF NOT EXISTS conversation_observations (
            conversation_observation_id INTEGER PRIMARY KEY,
            archive_id INTEGER NOT NULL REFERENCES archives(archive_id) ON DELETE CASCADE,
            normalization_version INTEGER NOT NULL,
            conversation_id TEXT NOT NULL,
            title TEXT,
            create_time_utc TEXT,
            update_time_utc TEXT,
            current_node TEXT,
            active_path_status TEXT NOT NULL,
            source_fingerprint TEXT NOT NULL,
            graph_fingerprint TEXT NOT NULL,
            UNIQUE(archive_id, normalization_version, conversation_id)
        );

        CREATE TABLE IF NOT EXISTS conversation_observation_sources (
            conversation_observation_id INTEGER NOT NULL
                REFERENCES conversation_observations(conversation_observation_id) ON DELETE CASCADE,
            member_id INTEGER NOT NULL REFERENCES archive_members(member_id) ON DELETE CASCADE,
            PRIMARY KEY(conversation_observation_id, member_id)
        );

        CREATE TABLE IF NOT EXISTS conversation_active_paths (
            conversation_observation_id INTEGER PRIMARY KEY
                REFERENCES conversation_observations(conversation_observation_id) ON DELETE CASCADE,
            node_order_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS message_versions (
            message_version_id INTEGER PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            normalization_version INTEGER NOT NULL,
            record_fingerprint TEXT NOT NULL,
            message_id TEXT,
            parent_id TEXT,
            evidence_class TEXT NOT NULL,
            content_type TEXT,
            text TEXT,
            create_time_utc TEXT,
            update_time_utc TEXT,
            tool_name TEXT,
            UNIQUE(conversation_id, node_id, normalization_version, record_fingerprint)
        );

        CREATE TABLE IF NOT EXISTS message_observations (
            message_observation_id INTEGER PRIMARY KEY,
            archive_id INTEGER NOT NULL REFERENCES archives(archive_id) ON DELETE CASCADE,
            normalization_version INTEGER NOT NULL,
            conversation_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            message_version_id INTEGER NOT NULL
                REFERENCES message_versions(message_version_id),
            source_node_fingerprint TEXT NOT NULL,
            is_active_path INTEGER NOT NULL CHECK(is_active_path IN (0, 1)),
            extraction_status TEXT NOT NULL,
            evidence_class TEXT NOT NULL,
            UNIQUE(archive_id, normalization_version, conversation_id, node_id)
        );

        CREATE TABLE IF NOT EXISTS message_observation_sources (
            message_observation_id INTEGER NOT NULL
                REFERENCES message_observations(message_observation_id) ON DELETE CASCADE,
            member_id INTEGER NOT NULL REFERENCES archive_members(member_id) ON DELETE CASCADE,
            PRIMARY KEY(message_observation_id, member_id)
        );

        CREATE TABLE IF NOT EXISTS conversations (
            conversation_id TEXT PRIMARY KEY,
            preferred_conversation_observation_id INTEGER
                REFERENCES conversation_observations(conversation_observation_id),
            latest_seen_status TEXT NOT NULL DEFAULT 'unresolved',
            title TEXT,
            create_time_utc TEXT,
            update_time_utc TEXT,
            current_node TEXT,
            active_path_status TEXT
        );

        CREATE TABLE IF NOT EXISTS messages (
            conversation_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            preferred_message_version_id INTEGER REFERENCES message_versions(message_version_id),
            preferred_message_observation_id INTEGER REFERENCES message_observations(message_observation_id),
            is_active_path INTEGER NOT NULL CHECK(is_active_path IN (0, 1)),
            evidence_class TEXT NOT NULL,
            extraction_status TEXT NOT NULL,
            PRIMARY KEY(conversation_id, node_id)
        );

        CREATE TABLE IF NOT EXISTS attachments (
            attachment_id INTEGER PRIMARY KEY,
            archive_id INTEGER REFERENCES archives(archive_id) ON DELETE CASCADE,
            conversation_id TEXT,
            node_id TEXT,
            locator TEXT,
            safe_filename TEXT,
            content_type TEXT
        );

        CREATE TABLE IF NOT EXISTS warnings (
            warning_id INTEGER PRIMARY KEY,
            archive_id INTEGER REFERENCES archives(archive_id) ON DELETE CASCADE,
            normalization_version INTEGER,
            conversation_id TEXT,
            node_id TEXT,
            code TEXT NOT NULL,
            severity TEXT NOT NULL,
            message TEXT NOT NULL,
            source TEXT
        );
        """
    )


@dataclass(frozen=True, slots=True)
class LatestSeenStatus:
    status: str
    observation_id: int | None


def _stored_utc(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _observation_time(row: sqlite3.Row) -> datetime | None:
    return _stored_utc(row["update_time_utc"]) or _stored_utc(row["create_time_utc"])


def _clear_message_projection(conn: sqlite3.Connection, conversation_id: str) -> None:
    conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))


def recompute_latest_seen_conversation(
    conn: sqlite3.Connection,
    conversation_id: str,
) -> LatestSeenStatus:
    active_normalization = int(get_meta(conn, "active_normalization_version") or "0")
    rows = conn.execute(
        """
        SELECT co.*, a.archive_sha256
        FROM conversation_observations co
        JOIN archives a ON a.archive_id = co.archive_id
        WHERE co.conversation_id = ? AND co.normalization_version = ?
        """,
        (conversation_id, active_normalization),
    ).fetchall()

    if not rows:
        _clear_message_projection(conn, conversation_id)
        conn.execute("DELETE FROM conversations WHERE conversation_id = ?", (conversation_id,))
        return LatestSeenStatus("missing", None)

    times = [_observation_time(row) for row in rows]
    selected: sqlite3.Row | None = None
    status = "resolved"
    if any(value is None for value in times):
        status = "ambiguous"
    else:
        assert all(value is not None for value in times)
        latest_time = max(value for value in times if value is not None)
        tied = [
            row
            for row, value in zip(rows, times, strict=True)
            if value == latest_time
        ]
        if len(tied) == 1:
            selected = tied[0]
        else:
            fingerprints = {
                (row["source_fingerprint"], row["graph_fingerprint"])
                for row in tied
            }
            if len(fingerprints) == 1:
                selected = min(tied, key=lambda row: row["archive_sha256"])
            else:
                status = "ambiguous"

    _clear_message_projection(conn, conversation_id)
    if selected is None:
        conn.execute(
            """
            INSERT INTO conversations(
                conversation_id, preferred_conversation_observation_id, latest_seen_status,
                title, create_time_utc, update_time_utc, current_node, active_path_status
            ) VALUES (?, NULL, ?, NULL, NULL, NULL, NULL, NULL)
            ON CONFLICT(conversation_id) DO UPDATE SET
                preferred_conversation_observation_id = NULL,
                latest_seen_status = excluded.latest_seen_status,
                title = NULL,
                create_time_utc = NULL,
                update_time_utc = NULL,
                current_node = NULL,
                active_path_status = NULL
            """,
            (conversation_id, status),
        )
        return LatestSeenStatus(status, None)

    observation_id = int(selected["conversation_observation_id"])
    conn.execute(
        """
        INSERT INTO conversations(
            conversation_id, preferred_conversation_observation_id, latest_seen_status,
            title, create_time_utc, update_time_utc, current_node, active_path_status
        ) VALUES (?, ?, 'resolved', ?, ?, ?, ?, ?)
        ON CONFLICT(conversation_id) DO UPDATE SET
            preferred_conversation_observation_id = excluded.preferred_conversation_observation_id,
            latest_seen_status = 'resolved',
            title = excluded.title,
            create_time_utc = excluded.create_time_utc,
            update_time_utc = excluded.update_time_utc,
            current_node = excluded.current_node,
            active_path_status = excluded.active_path_status
        """,
        (
            conversation_id,
            observation_id,
            selected["title"],
            selected["create_time_utc"],
            selected["update_time_utc"],
            selected["current_node"],
            selected["active_path_status"],
        ),
    )
    message_rows = conn.execute(
        """
        SELECT mo.message_observation_id, mo.node_id, mo.message_version_id,
               mo.is_active_path, mo.evidence_class, mo.extraction_status
        FROM message_observations mo
        WHERE mo.archive_id = ? AND mo.normalization_version = ?
          AND mo.conversation_id = ?
        ORDER BY mo.node_id
        """,
        (selected["archive_id"], active_normalization, conversation_id),
    ).fetchall()
    for message in message_rows:
        conn.execute(
            """
            INSERT INTO messages(
                conversation_id, node_id, preferred_message_version_id,
                preferred_message_observation_id, is_active_path, evidence_class,
                extraction_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                conversation_id,
                message["node_id"],
                message["message_version_id"],
                message["message_observation_id"],
                message["is_active_path"],
                message["evidence_class"],
                message["extraction_status"],
            ),
        )
    return LatestSeenStatus("resolved", observation_id)


def _recompute_all_latest_seen(conn: sqlite3.Connection) -> None:
    active_normalization = int(get_meta(conn, "active_normalization_version") or "0")
    conn.execute("DELETE FROM messages")
    conn.execute("DELETE FROM conversations")
    conversation_ids = [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT conversation_id
            FROM conversation_observations
            WHERE normalization_version = ?
            ORDER BY conversation_id
            """,
            (active_normalization,),
        )
    ]
    for conversation_id in conversation_ids:
        recompute_latest_seen_conversation(conn, str(conversation_id))


def ensure_schema(conn: sqlite3.Connection) -> None:
    _ensure_base_schema(conn)
    _ensure_evidence_schema(conn)
    conn.commit()


class IngestSession:
    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        archive_identity: ArchiveIdentity,
        normalization_version: int,
        parser_version: str,
        archive_id: int,
        unchanged: bool,
        run_id: int | None,
    ) -> None:
        self.conn = conn
        self.archive_identity = archive_identity
        self.normalization_version = normalization_version
        self.parser_version = parser_version
        self.archive_id = archive_id
        self.unchanged = unchanged
        self.run_id = run_id
        self._closed = False
        self._member_ids: dict[tuple[int, ...], int] = {}
        self._conversation_ids: set[str] = set()
        self._active_paths_backfilled = 0

    @property
    def needs_payloads(self) -> bool:
        self._assert_open()
        return not self.unchanged or self.conn.execute(
            """
            SELECT 1 FROM conversation_observations co
            WHERE co.archive_id = ? AND co.normalization_version = ?
              AND co.active_path_status = 'resolved'
              AND NOT EXISTS (
                  SELECT 1 FROM conversation_active_paths cap
                  WHERE cap.conversation_observation_id = co.conversation_observation_id
              )
            LIMIT 1
            """,
            (self.archive_id, self.normalization_version),
        ).fetchone() is not None

    def _assert_open(self) -> None:
        if self._closed:
            raise HistoryMinerDatabaseError("Ingest session is already closed")

    def _rollback_conflict(self, message: str) -> None:
        if not self.unchanged and not self._closed:
            self.conn.rollback()
        self._closed = True
        raise IngestConflictError(message)

    def add_member(self, member: SourceMemberRef) -> None:
        self._assert_open()
        if self.unchanged:
            return
        entry_path = _entry_path_text(member.entry_path)
        row = self.conn.execute(
            """
            SELECT member_id, logical_name, nested_path, member_size, compressed_size
            FROM archive_members
            WHERE archive_id = ? AND entry_path = ?
            """,
            (self.archive_id, entry_path),
        ).fetchone()
        if row is None:
            cursor = self.conn.execute(
                """
                INSERT INTO archive_members(
                    archive_id, entry_path, logical_name, nested_path,
                    member_size, compressed_size
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    self.archive_id,
                    entry_path,
                    member.logical_name,
                    member.nested_path,
                    member.member_size,
                    member.compressed_size,
                ),
            )
            member_id = int(cursor.lastrowid)
        else:
            observed = (
                row["logical_name"],
                row["nested_path"],
                row["member_size"],
                row["compressed_size"],
            )
            expected = (
                member.logical_name,
                member.nested_path,
                member.member_size,
                member.compressed_size,
            )
            if observed != expected:
                self._rollback_conflict("Source archive member identity conflicts within one archive")
            member_id = int(row["member_id"])
        self._member_ids[member.entry_path] = member_id

    def _member_id_for(self, member: SourceMemberRef) -> int:
        try:
            return self._member_ids[member.entry_path]
        except KeyError as exc:
            raise HistoryMinerDatabaseError(
                "Source member must be registered before its conversations"
            ) from exc

    def _store_active_path(self, observation_id: int, conversation: ParsedConversation) -> int:
        if conversation.active_path_status != "resolved":
            return 0
        # Preserve the path across graph nodes that have no message to store.
        return self.conn.execute(
            "INSERT OR IGNORE INTO conversation_active_paths (conversation_observation_id, node_order_json) VALUES (?, ?)",
            (observation_id, json.dumps(conversation.active_node_ids)),
        ).rowcount

    def add_conversation(self, conversation: ParsedConversation) -> None:
        self._assert_open()
        row = self.conn.execute(
            """
            SELECT conversation_observation_id, source_fingerprint, graph_fingerprint,
                   active_path_status
            FROM conversation_observations
            WHERE archive_id = ? AND normalization_version = ? AND conversation_id = ?
            """,
            (self.archive_id, self.normalization_version, conversation.conversation_id),
        ).fetchone()
        if self.unchanged:
            if row is not None and row["active_path_status"] == "resolved":
                self._active_paths_backfilled += self._store_active_path(row["conversation_observation_id"], conversation)
            return

        member_id = self._member_id_for(conversation.source)
        self._conversation_ids.add(conversation.conversation_id)
        source_fingerprint = _fingerprint(conversation.raw)
        graph_fingerprint = _graph_fingerprint(conversation)
        if row is None:
            cursor = self.conn.execute(
                """
                INSERT INTO conversation_observations(
                    archive_id, normalization_version, conversation_id, title,
                    create_time_utc, update_time_utc, current_node,
                    active_path_status, source_fingerprint, graph_fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.archive_id,
                    self.normalization_version,
                    conversation.conversation_id,
                    conversation.title,
                    _iso_or_none(conversation.create_time_utc),
                    _iso_or_none(conversation.update_time_utc),
                    conversation.current_node,
                    conversation.active_path_status,
                    source_fingerprint,
                    graph_fingerprint,
                ),
            )
            conversation_observation_id = int(cursor.lastrowid)
        else:
            if (
                row["source_fingerprint"] != source_fingerprint
                or row["graph_fingerprint"] != graph_fingerprint
                or row["active_path_status"] != conversation.active_path_status
            ):
                self._rollback_conflict(
                    "Conflicting canonical conversation appears within one source archive"
                )
            conversation_observation_id = int(row["conversation_observation_id"])

        inserted = self._store_active_path(conversation_observation_id, conversation)
        if row is not None:
            self._active_paths_backfilled += inserted

        self.conn.execute(
            """
            INSERT OR IGNORE INTO conversation_observation_sources(
                conversation_observation_id, member_id
            ) VALUES (?, ?)
            """,
            (conversation_observation_id, member_id),
        )

        mapping = conversation.raw.get("mapping")
        mapping = mapping if isinstance(mapping, dict) else {}
        for message in conversation.messages:
            node_raw = mapping.get(message.node_id)
            if not isinstance(node_raw, dict):
                self._rollback_conflict("Normalized message has no matching source node")
            source_node_fingerprint = _fingerprint(node_raw)
            record_fingerprint = _record_fingerprint(message, self.normalization_version)

            self.conn.execute(
                """
                INSERT OR IGNORE INTO message_versions(
                    conversation_id, node_id, normalization_version,
                    record_fingerprint, message_id, parent_id,
                    evidence_class, content_type, text,
                    create_time_utc, update_time_utc, tool_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message.conversation_id,
                    message.node_id,
                    self.normalization_version,
                    record_fingerprint,
                    message.message_id,
                    message.parent_id,
                    message.evidence_class.value,
                    message.content_type,
                    message.text,
                    _iso_or_none(message.create_time_utc),
                    _iso_or_none(message.update_time_utc),
                    message.tool_name,
                ),
            )
            version_row = self.conn.execute(
                """
                SELECT message_version_id
                FROM message_versions
                WHERE conversation_id = ? AND node_id = ?
                  AND normalization_version = ? AND record_fingerprint = ?
                """,
                (
                    message.conversation_id,
                    message.node_id,
                    self.normalization_version,
                    record_fingerprint,
                ),
            ).fetchone()
            assert version_row is not None
            message_version_id = int(version_row["message_version_id"])

            observation = self.conn.execute(
                """
                SELECT message_observation_id, message_version_id,
                       source_node_fingerprint, is_active_path, evidence_class
                FROM message_observations
                WHERE archive_id = ? AND normalization_version = ?
                  AND conversation_id = ? AND node_id = ?
                """,
                (
                    self.archive_id,
                    self.normalization_version,
                    message.conversation_id,
                    message.node_id,
                ),
            ).fetchone()
            if observation is None:
                cursor = self.conn.execute(
                    """
                    INSERT INTO message_observations(
                        archive_id, normalization_version, conversation_id, node_id,
                        message_version_id, source_node_fingerprint, is_active_path,
                        extraction_status, evidence_class
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        self.archive_id,
                        self.normalization_version,
                        message.conversation_id,
                        message.node_id,
                        message_version_id,
                        source_node_fingerprint,
                        1 if message.is_active_path else 0,
                        _extraction_status(message),
                        message.evidence_class.value,
                    ),
                )
                message_observation_id = int(cursor.lastrowid)
            else:
                if (
                    int(observation["message_version_id"]) != message_version_id
                    or observation["source_node_fingerprint"] != source_node_fingerprint
                    or int(observation["is_active_path"]) != (1 if message.is_active_path else 0)
                    or observation["evidence_class"] != message.evidence_class.value
                ):
                    self._rollback_conflict(
                        "Conflicting canonical node appears within one source archive"
                    )
                message_observation_id = int(observation["message_observation_id"])

            self.conn.execute(
                """
                INSERT OR IGNORE INTO message_observation_sources(
                    message_observation_id, member_id
                ) VALUES (?, ?)
                """,
                (message_observation_id, member_id),
            )

    def commit(self) -> IngestResult:
        self._assert_open()
        if self.unchanged:
            evidence_revision = int(get_meta(self.conn, "evidence_revision") or "0")
            self.conn.commit()
            self._closed = True
            return IngestResult(
                evidence="UNCHANGED",
                archive_id=self.archive_id,
                normalization_version=self.normalization_version,
                evidence_revision=evidence_revision,
                active_paths_backfilled=self._active_paths_backfilled,
            )

        foreign_key_rows = self.conn.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_key_rows:
            self.conn.rollback()
            self._closed = True
            raise HistoryMinerDatabaseError("Foreign key check failed before ingest commit")

        assert self.run_id is not None
        current_normalization = int(
            get_meta(self.conn, "active_normalization_version") or "0"
        )
        active_changed = self.normalization_version > current_normalization
        if active_changed:
            set_meta(
                self.conn,
                "active_normalization_version",
                str(self.normalization_version),
            )

        active_normalization = int(
            get_meta(self.conn, "active_normalization_version") or "0"
        )
        if active_changed:
            _recompute_all_latest_seen(self.conn)
        elif self.normalization_version == active_normalization:
            for conversation_id in sorted(self._conversation_ids):
                recompute_latest_seen_conversation(self.conn, conversation_id)

        self.conn.execute(
            "UPDATE runs SET status = 'COMMITTED' WHERE run_id = ?",
            (self.run_id,),
        )
        evidence_revision = int(get_meta(self.conn, "evidence_revision") or "0") + 1
        set_meta(self.conn, "evidence_revision", str(evidence_revision))
        self.conn.commit()
        self._closed = True

        quick = self.conn.execute("PRAGMA quick_check").fetchone()
        if quick is None or quick[0] != "ok":
            raise HistoryMinerDatabaseError("SQLite quick_check failed after ingest commit")

        return IngestResult(
            evidence="COMMITTED",
            archive_id=self.archive_id,
            normalization_version=self.normalization_version,
            evidence_revision=evidence_revision,
            active_paths_backfilled=self._active_paths_backfilled,
        )


def begin_ingest(
    conn: sqlite3.Connection,
    *,
    archive_identity: ArchiveIdentity,
    normalization_version: int,
    parser_version: str,
) -> IngestSession:
    if normalization_version <= 0:
        raise ValueError("normalization_version must be positive")
    if not parser_version:
        raise ValueError("parser_version must be non-empty")

    ensure_schema(conn)
    begin_immediate(conn)
    try:
        archive_row = conn.execute(
            "SELECT archive_id FROM archives WHERE archive_sha256 = ?",
            (archive_identity.sha256,),
        ).fetchone()
        if archive_row is None:
            cursor = conn.execute(
                """
                INSERT INTO archives(archive_sha256, basename, byte_size)
                VALUES (?, ?, ?)
                """,
                (
                    archive_identity.sha256,
                    archive_identity.basename,
                    archive_identity.byte_size,
                ),
            )
            archive_id = int(cursor.lastrowid)
        else:
            archive_id = int(archive_row["archive_id"])

        committed = conn.execute(
            """
            SELECT run_id FROM runs
            WHERE archive_id = ? AND normalization_version = ? AND status = 'COMMITTED'
            """,
            (archive_id, normalization_version),
        ).fetchone()
        if committed is not None:
            # Keep the transaction open so any missing paths are stored atomically.
            return IngestSession(
                conn,
                archive_identity=archive_identity,
                normalization_version=normalization_version,
                parser_version=parser_version,
                archive_id=archive_id,
                unchanged=True,
                run_id=None,
            )

        cursor = conn.execute(
            """
            INSERT INTO runs(archive_id, normalization_version, parser_version, status)
            VALUES (?, ?, ?, 'IN_PROGRESS')
            """,
            (archive_id, normalization_version, parser_version),
        )
        run_id = int(cursor.lastrowid)
        return IngestSession(
            conn,
            archive_identity=archive_identity,
            normalization_version=normalization_version,
            parser_version=parser_version,
            archive_id=archive_id,
            unchanged=False,
            run_id=run_id,
        )
    except Exception:
        conn.rollback()
        raise
