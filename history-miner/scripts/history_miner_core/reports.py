from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

from .analysis import (
    build_activity_timeline,
    build_project_candidates,
    build_summary,
    build_term_frequency,
    build_tool_events,
)
from .database import get_meta
from .privacy import redact_for_display, scan_text

_DETERMINISTIC_FILES = (
    "conversations.csv",
    "activity_timeline.csv",
    "term_frequency.csv",
    "project_candidates.csv",
    "tool_events.csv",
    "summary.json",
    "schema_report.json",
    "privacy_report.json",
)
_ALL_SNAPSHOT_FILES = set(_DETERMINISTIC_FILES) | {"report_manifest.json"}
_FORMULA_TRIGGERS = frozenset("=+-@＝＋－＠")
_CONTROL_TRIGGERS = frozenset("\t\r\n")
_KNOWN_CONTENT_TYPES = frozenset(
    {
        "text",
        "multimodal_text",
        "user_editable_context",
        "reasoning",
        "thoughts",
        "analysis",
        "tool_call",
        "tool_result",
    }
)


@dataclass(frozen=True, slots=True)
class ReportOptions:
    top_term_limit: int = 20

    def __post_init__(self) -> None:
        if self.top_term_limit <= 0:
            raise ValueError("top_term_limit must be positive")


@dataclass(frozen=True, slots=True)
class ReportResult:
    state: str
    snapshot: str
    evidence_revision: int
    analysis_version: int
    options_fingerprint: str


def neutralize_csv_cell(value: object) -> object:
    if not isinstance(value, str) or not value:
        return value
    leading_length = len(value) - len(value.lstrip())
    leading = value[:leading_length]
    effective = value.lstrip()
    dangerous_control = any(character in _CONTROL_TRIGGERS for character in leading)
    dangerous_formula = bool(effective and effective[0] in _FORMULA_TRIGGERS)
    if dangerous_control or dangerous_formula or value[0] in _CONTROL_TRIGGERS:
        return "'" + value
    return value


def _safe_csv_cell(value: object) -> object:
    if isinstance(value, str):
        return neutralize_csv_cell(redact_for_display(value))
    return value


def _canonical_json_bytes(value: object) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _write_json(path: Path, value: object) -> None:
    path.write_bytes(_canonical_json_bytes(value))


def _write_csv(path: Path, fieldnames: Sequence[str], rows: Iterable[dict[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _safe_csv_cell(row.get(key)) for key in fieldnames})


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _options_fingerprint(options: ReportOptions) -> str:
    encoded = json.dumps(
        asdict(options),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _conversations_rows(conn: sqlite3.Connection) -> list[dict[str, object]]:
    rows = conn.execute(
        """
        SELECT c.conversation_id, c.title, c.create_time_utc, c.update_time_utc,
               c.latest_seen_status, c.active_path_status,
               SUM(CASE WHEN m.is_active_path = 1 AND m.evidence_class = 'user-authored'
                        THEN 1 ELSE 0 END) AS active_user_authored_message_count
        FROM conversations c
        LEFT JOIN messages m ON m.conversation_id = c.conversation_id
        GROUP BY c.conversation_id, c.title, c.create_time_utc, c.update_time_utc,
                 c.latest_seen_status, c.active_path_status
        ORDER BY c.conversation_id
        """
    ).fetchall()
    return [
        {
            "conversation_id": row["conversation_id"],
            "title": row["title"],
            "create_time_utc": row["create_time_utc"],
            "update_time_utc": row["update_time_utc"],
            "latest_seen_status": row["latest_seen_status"],
            "active_path_status": row["active_path_status"],
            "ambiguous": 1 if row["latest_seen_status"] == "ambiguous" else 0,
            "active_user_authored_message_count": int(row["active_user_authored_message_count"] or 0),
        }
        for row in rows
    ]


def _schema_report(conn: sqlite3.Connection) -> dict[str, object]:
    evidence_counts = {
        str(row[0]): int(row[1])
        for row in conn.execute(
            "SELECT evidence_class, COUNT(*) FROM message_observations GROUP BY evidence_class ORDER BY evidence_class"
        )
    }
    content_counts: dict[str, int] = {}
    for row in conn.execute(
        "SELECT content_type, COUNT(*) FROM message_versions GROUP BY content_type ORDER BY content_type"
    ):
        content_type = row[0]
        key = str(content_type) if content_type in _KNOWN_CONTENT_TYPES else "<unknown>"
        content_counts[key] = content_counts.get(key, 0) + int(row[1])
    path_counts = {
        str(row[0]): int(row[1])
        for row in conn.execute(
            "SELECT active_path_status, COUNT(*) FROM conversation_observations GROUP BY active_path_status ORDER BY active_path_status"
        )
    }
    warning_counts = {
        str(row[0]): int(row[1])
        for row in conn.execute(
            "SELECT code, COUNT(*) FROM warnings GROUP BY code ORDER BY code"
        )
    }
    return {
        "evidence_class_counts": evidence_counts,
        "content_type_counts": content_counts,
        "active_path_status_counts": path_counts,
        "warning_code_counts": warning_counts,
    }


def _privacy_report(conn: sqlite3.Connection) -> dict[str, object]:
    active_normalization = int(get_meta(conn, "active_normalization_version") or "0")
    sources: list[tuple[str, str]] = []
    for row in conn.execute(
        """
        SELECT conversation_id, node_id, text, tool_name
        FROM message_versions
        WHERE normalization_version = ?
        ORDER BY conversation_id, node_id, message_version_id
        """,
        (active_normalization,),
    ):
        locator = f"message:{redact_for_display(str(row['conversation_id']))}:{redact_for_display(str(row['node_id']))}"
        if isinstance(row["text"], str):
            sources.append((locator, row["text"]))
        if isinstance(row["tool_name"], str):
            sources.append((locator + ":tool-name", row["tool_name"]))
    for row in conn.execute(
        """
        SELECT conversation_id, title
        FROM conversation_observations
        WHERE normalization_version = ? AND title IS NOT NULL
        ORDER BY conversation_id, conversation_observation_id
        """,
        (active_normalization,),
    ):
        locator = f"conversation-title:{redact_for_display(str(row['conversation_id']))}"
        sources.append((locator, str(row["title"])))

    raw_findings: list[tuple[str, str, str, int, int]] = []
    for locator, text in sources:
        for finding in scan_text(text):
            raw_findings.append(
                (locator, finding.detector_id, finding.severity, finding.start, finding.end)
            )
    raw_findings.sort()
    findings = [
        {
            "finding_id": f"F{index:06d}",
            "locator": locator,
            "detector_id": detector_id,
            "severity": severity,
            "masked_preview": "[REDACTED]",
        }
        for index, (locator, detector_id, severity, _start, _end) in enumerate(raw_findings, start=1)
    ]
    return {
        "finding_count": len(findings),
        "findings": findings,
    }


def _snapshot_payloads(conn: sqlite3.Connection, options: ReportOptions) -> dict[str, object]:
    term_rows = build_term_frequency(conn)
    projects = build_project_candidates(conn)
    tools = build_tool_events(conn)
    timeline = build_activity_timeline(conn)
    summary = build_summary(conn)
    summary["top_terms"] = summary["top_terms"][: options.top_term_limit]  # type: ignore[index]
    summary["top_technical_identifiers"] = summary["top_technical_identifiers"][: options.top_term_limit]  # type: ignore[index]
    return {
        "conversations": _conversations_rows(conn),
        "timeline": timeline,
        "terms": term_rows,
        "projects": projects,
        "tools": tools,
        "summary": summary,
        "schema": _schema_report(conn),
        "privacy": _privacy_report(conn),
    }


def _write_snapshot_files(
    conn: sqlite3.Connection,
    staging: Path,
    options: ReportOptions,
    *,
    evidence_revision: int,
    analysis_version: int,
    options_fingerprint: str,
) -> dict[str, str]:
    payloads = _snapshot_payloads(conn, options)
    _write_csv(
        staging / "conversations.csv",
        (
            "conversation_id",
            "title",
            "create_time_utc",
            "update_time_utc",
            "latest_seen_status",
            "active_path_status",
            "ambiguous",
            "active_user_authored_message_count",
        ),
        payloads["conversations"],  # type: ignore[arg-type]
    )
    _write_csv(
        staging / "activity_timeline.csv",
        ("date_utc", "user_message_count", "conversation_count", "character_count"),
        (asdict(row) for row in payloads["timeline"]),  # type: ignore[union-attr]
    )
    _write_csv(
        staging / "term_frequency.csv",
        (
            "normalized_term",
            "display_form",
            "kind",
            "message_count",
            "conversation_count",
            "first_observed_utc",
            "last_observed_utc",
        ),
        (asdict(row) for row in payloads["terms"]),  # type: ignore[union-attr]
    )
    _write_csv(
        staging / "project_candidates.csv",
        ("normalized_label", "display_label", "confidence", "basis", "conversation_count"),
        (asdict(row) for row in payloads["projects"]),  # type: ignore[union-attr]
    )
    _write_csv(
        staging / "tool_events.csv",
        ("tool_name", "conversation_id", "node_id", "content_type", "basis"),
        (asdict(row) for row in payloads["tools"]),  # type: ignore[union-attr]
    )
    _write_json(staging / "summary.json", payloads["summary"])
    _write_json(staging / "schema_report.json", payloads["schema"])
    _write_json(staging / "privacy_report.json", payloads["privacy"])

    output_hashes = {name: _sha256(staging / name) for name in _DETERMINISTIC_FILES}
    manifest = {
        "evidence_revision": evidence_revision,
        "analysis_version": analysis_version,
        "options_fingerprint": options_fingerprint,
        "output_hashes": output_hashes,
        "generated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    _write_json(staging / "report_manifest.json", manifest)
    return output_hashes


def _atomic_write_current_real(report_root: Path, pointer: dict[str, object]) -> None:
    report_root.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".current-", suffix=".tmp", dir=report_root)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(_canonical_json_bytes(pointer))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, report_root / "current.json")
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def _atomic_write_current(report_root: Path, pointer: dict[str, object]) -> None:
    _atomic_write_current_real(report_root, pointer)


def _snapshot_is_complete(snapshot: Path) -> bool:
    return snapshot.is_dir() and {path.name for path in snapshot.iterdir()} == _ALL_SNAPSHOT_FILES


def generate_report_snapshot(
    conn: sqlite3.Connection,
    report_root: Path,
    options: ReportOptions | None = None,
) -> ReportResult:
    options = options or ReportOptions()
    report_root = Path(report_root)
    snapshots = report_root / "snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)

    evidence_revision = int(get_meta(conn, "evidence_revision") or "0")
    analysis_version = int(get_meta(conn, "analysis_version") or "0")
    options_fingerprint = _options_fingerprint(options)
    snapshot_name = (
        f"e{evidence_revision:08d}-a{analysis_version:04d}-{options_fingerprint[:12]}"
    )
    final_snapshot = snapshots / snapshot_name
    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=snapshots))
    try:
        _write_snapshot_files(
            conn,
            staging,
            options,
            evidence_revision=evidence_revision,
            analysis_version=analysis_version,
            options_fingerprint=options_fingerprint,
        )
        if final_snapshot.exists():
            if not _snapshot_is_complete(final_snapshot):
                raise RuntimeError("Existing report snapshot is incomplete")
            shutil.rmtree(staging)
        else:
            os.replace(staging, final_snapshot)

        if not _snapshot_is_complete(final_snapshot):
            raise RuntimeError("Report snapshot is incomplete before publication")
        pointer = {
            "snapshot": f"snapshots/{snapshot_name}",
            "evidence_revision": evidence_revision,
            "analysis_version": analysis_version,
            "options_fingerprint": options_fingerprint,
            "generated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        _atomic_write_current(report_root, pointer)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        # If the complete directory was already renamed, deliberately keep it as
        # an orphan snapshot. The old current pointer remains authoritative.
        raise

    return ReportResult(
        state="CURRENT",
        snapshot=f"snapshots/{snapshot_name}",
        evidence_revision=evidence_revision,
        analysis_version=analysis_version,
        options_fingerprint=options_fingerprint,
    )


def _verify_current_snapshot(report_root: Path, pointer: dict[str, object]) -> bool:
    snapshot_value = pointer.get("snapshot")
    if not isinstance(snapshot_value, str):
        return False
    snapshot = report_root / snapshot_value
    if not _snapshot_is_complete(snapshot):
        return False
    try:
        manifest = json.loads((snapshot / "report_manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    output_hashes = manifest.get("output_hashes")
    if not isinstance(output_hashes, dict):
        return False
    for name in _DETERMINISTIC_FILES:
        expected = output_hashes.get(name)
        if not isinstance(expected, str) or _sha256(snapshot / name) != expected:
            return False
    return True


def read_current_report_state(
    report_root: Path,
    conn: sqlite3.Connection,
    options: ReportOptions | None = None,
) -> str:
    options = options or ReportOptions()
    report_root = Path(report_root)
    current = report_root / "current.json"
    if not current.is_file():
        return "MISSING"
    try:
        pointer = json.loads(current.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "STALE"
    if not isinstance(pointer, dict) or not _verify_current_snapshot(report_root, pointer):
        return "STALE"
    if pointer.get("evidence_revision") != int(get_meta(conn, "evidence_revision") or "0"):
        return "STALE"
    if pointer.get("analysis_version") != int(get_meta(conn, "analysis_version") or "0"):
        return "STALE"
    if pointer.get("options_fingerprint") != _options_fingerprint(options):
        return "STALE"
    return "CURRENT"
