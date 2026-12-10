from __future__ import annotations

import ntpath
import os
import re
from contextlib import closing
from pathlib import Path

from .archive import (
    ArchiveBlockedError,
    inspect_archive,
    open_archive_payload_stream,
)
from .database import (
    ArchiveIdentity,
    HistoryMinerDatabaseError,
    begin_ingest,
    open_history_db,
)
from .models import NORMALIZATION_VERSION, PARSER_VERSION, InspectStatus, ResourceLimits
from .parser import parse_conversation
from .reports import ReportOptions, generate_report_snapshot, read_current_report_state
from .search import refresh_search_index, search_messages

_WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")


def canonical_path_key(path: str | os.PathLike[str]) -> tuple[str, str]:
    raw = os.fspath(path)
    if _WINDOWS_ABSOLUTE.match(raw) or "\\" in raw:
        normalized = ntpath.normcase(ntpath.normpath(raw.replace("/", "\\")))
        return "windows", normalized
    resolved = Path(raw).expanduser().resolve(strict=False)
    return "native", os.path.normcase(str(resolved))


def default_report_root(db_path: Path) -> Path:
    db_path = Path(db_path).expanduser().resolve(strict=False)
    return db_path.parent / "reports"


def _assert_distinct_paths(source: Path, db: Path, report_root: Path) -> None:
    values = {
        "source": canonical_path_key(source),
        "database": canonical_path_key(db),
        "reports": canonical_path_key(report_root),
    }
    if len(set(values.values())) != len(values):
        raise ArchiveBlockedError("Source, database, and report paths must not alias")


def _warning_dict(warning) -> dict[str, object]:
    return {
        "code": warning.code,
        "severity": warning.severity,
        "message": warning.message,
        "source": warning.source,
    }


def inspect_pipeline(
    export_path: Path,
    *,
    limits: ResourceLimits | None = None,
) -> dict[str, object]:
    inspection = inspect_archive(Path(export_path), limits or ResourceLimits())
    return {
        "status": inspection.status.value,
        "archive_sha256": inspection.archive_sha256,
        "conversation_members": inspection.conversation_member_count,
        "conversation_count": inspection.conversation_count,
        "warnings": [_warning_dict(warning) for warning in inspection.warnings],
    }


def report_pipeline(
    db_path: Path,
    report_root: Path | None = None,
    *,
    options: ReportOptions | None = None,
) -> dict[str, object]:
    db_path = Path(db_path).expanduser().resolve(strict=False)
    root = Path(report_root).expanduser().resolve(strict=False) if report_root else default_report_root(db_path)
    conn = open_history_db(db_path, writable=False)
    try:
        result = generate_report_snapshot(conn, root, options or ReportOptions())
    finally:
        conn.close()
    return {
        "state": result.state,
        "snapshot": result.snapshot,
        "evidence_revision": result.evidence_revision,
        "analysis_version": result.analysis_version,
        "options_fingerprint": result.options_fingerprint,
        "report_root": str(root),
    }


def search_pipeline(
    db_path: Path,
    query: str,
    *,
    scope: str = "user",
    limit: int = 50,
) -> dict[str, object]:
    db_path = Path(db_path).expanduser().resolve(strict=False)
    conn = open_history_db(db_path, writable=False)
    try:
        result = search_messages(conn, query, scope=scope, limit=limit)
    finally:
        conn.close()
    return {
        "backend": result.backend,
        "index_state": result.index_state,
        "hits": [
            {
                "message_version_id": hit.message_version_id,
                "conversation_id": hit.conversation_id,
                "node_id": hit.node_id,
                "evidence_class": hit.evidence_class,
                "snippet": hit.snippet,
            }
            for hit in result.hits
        ],
    }


def ingest_pipeline(
    export_path: Path,
    db_path: Path,
    report_root: Path | None = None,
    *,
    limits: ResourceLimits | None = None,
    report_options: ReportOptions | None = None,
) -> dict[str, object]:
    export_path = Path(export_path).expanduser().resolve(strict=False)
    db_path = Path(db_path).expanduser().resolve(strict=False)
    root = Path(report_root).expanduser().resolve(strict=False) if report_root else default_report_root(db_path)
    _assert_distinct_paths(export_path, db_path, root)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    warnings: list[dict[str, object]] = []
    limits = limits or ResourceLimits()
    with open_archive_payload_stream(export_path, limits) as stream:
        identity = ArchiveIdentity(
            sha256=stream.archive_sha256,
            basename=export_path.name,
            byte_size=stream.byte_size,
        )
        conn = open_history_db(db_path, writable=True)
        try:
            session = begin_ingest(
                conn,
                archive_identity=identity,
                normalization_version=NORMALIZATION_VERSION,
                parser_version=PARSER_VERSION,
            )
            for member in stream.member_refs:
                session.add_member(member)
            if session.needs_payloads:
                for payload in stream.iter_payloads():
                    parsed = parse_conversation(
                        payload.raw,
                        payload.source,
                        record_index=payload.record_index,
                    )
                    session.add_conversation(parsed)
            ingest_result = session.commit()
            unchanged = ingest_result.evidence == "UNCHANGED"
            warnings.extend(_warning_dict(warning) for warning in stream.warnings)

            try:
                index_result = refresh_search_index(conn, reuse_current=unchanged)
                index_state = index_result.state
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                index_state = "STALE"
                warnings.append(
                    {
                        "code": "INDEX_REFRESH_FAILED",
                        "severity": "warning",
                        "message": "Evidence is committed but the derived search index is stale.",
                        "source": None,
                    }
                )
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    reports_state = "STALE"
    options = report_options or ReportOptions()
    try:
        if unchanged:
            with closing(open_history_db(db_path, writable=False)) as conn:
                reports_state = read_current_report_state(root, conn, options)
        if reports_state != "CURRENT":
            report_result = report_pipeline(db_path, root, options=options)
            reports_state = str(report_result["state"])
    except Exception:
        reports_state = "STALE"
        warnings.append(
            {
                "code": "REPORT_GENERATION_FAILED",
                "severity": "warning",
                "message": "Evidence is committed but the derived report snapshot is stale.",
                "source": None,
            }
        )

    return {
        "evidence": ingest_result.evidence,
        "index": index_state,
        "reports": reports_state,
        "evidence_revision": ingest_result.evidence_revision,
        "normalization_version": ingest_result.normalization_version,
        "report_root": str(root),
        "warnings": warnings,
        "active_paths_backfilled": ingest_result.active_paths_backfilled,
    }
