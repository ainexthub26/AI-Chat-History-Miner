from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from history_miner_core.archive import ArchiveBlockedError
from history_miner_core.database import DatabaseBusyError, HistoryMinerDatabaseError
from history_miner_core.models import ResourceLimits
from history_miner_core.pipeline import ingest_pipeline, inspect_pipeline, report_pipeline, search_pipeline


def _add_resource_options(parser: argparse.ArgumentParser) -> None:
    defaults = ResourceLimits()
    parser.add_argument("--max-members", type=int, default=defaults.max_archive_entries)
    parser.add_argument("--max-nested-depth", type=int, default=defaults.max_nested_depth)
    parser.add_argument(
        "--max-relevant-uncompressed-gib",
        type=float,
        default=defaults.max_relevant_uncompressed_bytes / 1024**3,
    )
    parser.add_argument(
        "--max-conversation-mib",
        type=float,
        default=defaults.max_conversation_bytes / 1024**2,
    )
    parser.add_argument(
        "--max-nested-spool-gib",
        type=float,
        default=defaults.max_nested_spool_bytes / 1024**3,
    )
    parser.add_argument("--compression-ratio-warn", type=float, default=defaults.compression_ratio_warn)
    parser.add_argument("--compression-ratio-block", type=float, default=defaults.compression_ratio_block)


def _limits(args: argparse.Namespace) -> ResourceLimits:
    if args.max_members <= 0 or args.max_nested_depth < 0:
        raise ValueError("resource limits must be positive")
    if args.max_relevant_uncompressed_gib <= 0 or args.max_conversation_mib <= 0:
        raise ValueError("resource size limits must be positive")
    if args.max_nested_spool_gib <= 0:
        raise ValueError("nested spool limit must be positive")
    if args.compression_ratio_warn <= 0 or args.compression_ratio_block <= 0:
        raise ValueError("compression ratio limits must be positive")
    defaults = ResourceLimits()
    return ResourceLimits(
        max_archive_entries=args.max_members,
        max_nested_depth=args.max_nested_depth,
        max_relevant_uncompressed_bytes=int(args.max_relevant_uncompressed_gib * 1024**3),
        max_conversation_bytes=int(args.max_conversation_mib * 1024**2),
        max_nested_spool_bytes=int(args.max_nested_spool_gib * 1024**3),
        compression_ratio_warn=args.compression_ratio_warn,
        compression_ratio_block=args.compression_ratio_block,
        compression_ratio_min_bytes=defaults.compression_ratio_min_bytes,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="history_miner.py")
    commands = parser.add_subparsers(dest="command", required=True)

    inspect_cmd = commands.add_parser("inspect")
    inspect_cmd.add_argument("export", type=Path)
    inspect_cmd.add_argument("--json", action="store_true")
    _add_resource_options(inspect_cmd)

    ingest_cmd = commands.add_parser("ingest")
    ingest_cmd.add_argument("export", type=Path)
    ingest_cmd.add_argument("--db", type=Path, required=True)
    ingest_cmd.add_argument("--out", type=Path)
    ingest_cmd.add_argument("--json", action="store_true")
    _add_resource_options(ingest_cmd)

    report_cmd = commands.add_parser("report")
    report_cmd.add_argument("--db", type=Path, required=True)
    report_cmd.add_argument("--out", type=Path)
    report_cmd.add_argument("--json", action="store_true")

    search_cmd = commands.add_parser("search")
    search_cmd.add_argument("--db", type=Path, required=True)
    search_cmd.add_argument("query")
    search_cmd.add_argument("--scope", choices=("user", "assistant", "visible", "all"), default="user")
    search_cmd.add_argument("--limit", type=int, default=50)
    search_cmd.add_argument("--json", action="store_true")
    return parser


def _emit(payload: dict[str, object], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")))
        return
    for key, value in payload.items():
        print(f"{key}: {value}")


def _error_payload(error: BaseException) -> dict[str, object]:
    return {
        "status": "ERROR",
        "error": error.__class__.__name__,
        "message": str(error),
    }


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(args.json)
    try:
        if args.command == "inspect":
            result = inspect_pipeline(args.export, limits=_limits(args))
            _emit(result, as_json=as_json)
            return 10 if result.get("status") == "BLOCKED" else 0
        if args.command == "ingest":
            result = ingest_pipeline(args.export, args.db, args.out, limits=_limits(args))
            _emit(result, as_json=as_json)
            return 30 if result.get("index") == "STALE" or result.get("reports") == "STALE" else 0
        if args.command == "report":
            result = report_pipeline(args.db, args.out)
            _emit(result, as_json=as_json)
            return 0
        if args.command == "search":
            result = search_pipeline(args.db, args.query, scope=args.scope, limit=args.limit)
            _emit(result, as_json=as_json)
            return 0
        raise RuntimeError("Unknown command")
    except DatabaseBusyError as exc:
        _emit(_error_payload(exc), as_json=as_json)
        return 21
    except ArchiveBlockedError as exc:
        _emit(_error_payload(exc), as_json=as_json)
        return 10
    except HistoryMinerDatabaseError as exc:
        _emit(_error_payload(exc), as_json=as_json)
        return 20
    except OSError as exc:
        _emit(_error_payload(exc), as_json=as_json)
        return 31 if args.command == "report" else 40
    except ValueError as exc:
        _emit(_error_payload(exc), as_json=as_json)
        return 10 if args.command in {"inspect", "ingest"} else 40
    except Exception as exc:
        _emit(_error_payload(exc), as_json=as_json)
        return 40


if __name__ == "__main__":
    raise SystemExit(main())
