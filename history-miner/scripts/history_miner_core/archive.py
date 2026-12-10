from __future__ import annotations

import hashlib
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .jsonstream import StrictJSONError, iter_strict_json_array
from .models import ConversationPayload, InspectStatus, ResourceLimits, SourceMemberRef, WarningRecord

_CONVERSATION_NAME = re.compile(r"^conversations(?:[-_](\d+))?\.json$", re.IGNORECASE)
_CONVERSATION_BUNDLE_NAME = re.compile(
    r"^(?:conversation-part-\d+|conversations__part-\d+|conversations__[0-9a-f]{64}-chatgpt-\d+)\.zip$",
    re.IGNORECASE,
)
_DRIVE_PATH = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True, slots=True)
class ArchiveInspection:
    status: InspectStatus
    archive_sha256: str
    conversation_member_count: int
    conversation_count: int
    member_names: tuple[str, ...]
    member_refs: tuple[SourceMemberRef, ...]
    warnings: tuple[WarningRecord, ...]


@dataclass(slots=True)
class _InspectionState:
    limits: ResourceLimits
    warnings: list[WarningRecord] = field(default_factory=list)
    member_names: list[str] = field(default_factory=list)
    member_refs: list[SourceMemberRef] = field(default_factory=list)
    conversation_count: int = 0
    archive_entries_seen: int = 0
    relevant_uncompressed_bytes: int = 0

    def warn(self, code: str, message: str, *, source: str | None = None) -> None:
        self.warnings.append(WarningRecord(code, "warning", message, source))

    def block(self, code: str, message: str, *, source: str | None = None) -> None:
        self.warnings.append(WarningRecord(code, "error", message, source))

    @property
    def blocked(self) -> bool:
        return any(w.severity == "error" for w in self.warnings)


def _stream_sha256(stream, *, chunk_bytes: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    while chunk := stream.read(chunk_bytes):
        digest.update(chunk)
    return digest.hexdigest()


def _candidate_number(name: str) -> int | None:
    match = _CONVERSATION_NAME.fullmatch(PurePosixPath(name.replace("\\", "/")).name)
    if not match:
        return None
    number = match.group(1)
    return 0 if number is None else int(number)


def _candidate_sort_key(info: zipfile.ZipInfo) -> tuple[int, str]:
    number = _candidate_number(info.filename)
    assert number is not None
    return number, info.filename.casefold()


def _is_conversation_bundle(name: str) -> bool:
    basename = PurePosixPath(name.replace("\\", "/")).name
    return _CONVERSATION_BUNDLE_NAME.fullmatch(basename) is not None


def _is_safe_member_path(name: str) -> bool:
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_PATH.match(normalized):
        return False
    parts = PurePosixPath(normalized).parts
    return ".." not in parts


def _looks_like_conversation(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    conversation_id = value.get("id")
    return (
        isinstance(conversation_id, str)
        and bool(conversation_id)
        and isinstance(value.get("mapping"), dict)
    )


def _logical_name(prefix: str, member_name: str) -> str:
    return f"{prefix}!{member_name}" if prefix else member_name


def _check_compression(
    info: zipfile.ZipInfo,
    *,
    logical_name: str,
    state: _InspectionState,
) -> bool:
    limits = state.limits
    if info.file_size < limits.compression_ratio_min_bytes:
        return True
    ratio = float("inf") if info.compress_size == 0 else info.file_size / info.compress_size
    if ratio > limits.compression_ratio_block:
        state.block(
            "COMPRESSION_RATIO_BLOCK",
            "Relevant archive member exceeds the compression-ratio hard limit.",
            source=logical_name,
        )
        return False
    if ratio > limits.compression_ratio_warn:
        state.warn(
            "COMPRESSION_RATIO_WARNING",
            "Relevant archive member exceeds the compression-ratio warning threshold.",
            source=logical_name,
        )
    return True


def _spool_nested_zip(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    logical_name: str,
    state: _InspectionState,
):
    limit = state.limits.max_nested_spool_bytes
    if info.file_size > limit:
        state.block(
            "NESTED_SPOOL_LIMIT",
            "Nested conversation ZIP exceeds the configured spool limit.",
            source=logical_name,
        )
        return None
    if not _check_compression(info, logical_name=logical_name, state=state):
        return None

    spool = tempfile.SpooledTemporaryFile(max_size=min(limit, 16 * 1024 * 1024), mode="w+b")
    copied = 0
    try:
        with archive.open(info, "r") as src:
            while chunk := src.read(1024 * 1024):
                copied += len(chunk)
                if copied > limit:
                    state.block(
                        "NESTED_SPOOL_LIMIT",
                        "Nested conversation ZIP exceeded the configured spool limit while reading.",
                        source=logical_name,
                    )
                    spool.close()
                    return None
                spool.write(chunk)
        spool.seek(0)
        return spool
    except Exception:
        spool.close()
        raise


def inspect_archive(path: Path, limits: ResourceLimits) -> ArchiveInspection:
    stream = ArchivePayloadStream(path, limits)
    try:
        stream.open()
        for _payload in stream.iter_payloads():
            pass
    except ArchiveBlockedError:
        pass
    finally:
        stream.close()

    if stream.state.blocked:
        status = InspectStatus.BLOCKED
    elif stream.state.warnings:
        status = InspectStatus.READY_WITH_WARNINGS
    else:
        status = InspectStatus.READY

    return ArchiveInspection(
        status=status,
        archive_sha256=stream.archive_sha256,
        conversation_member_count=len(stream.member_refs),
        conversation_count=stream.conversation_count,
        member_names=stream.member_names,
        member_refs=stream.member_refs,
        warnings=stream.warnings,
    )


# --- Single-pass ingest stream -------------------------------------------------


class ArchiveBlockedError(RuntimeError):
    """Raised when archive preflight or streamed conversation parsing is blocked."""

    def __init__(self, message: str, warnings: tuple[WarningRecord, ...] = ()) -> None:
        super().__init__(message)
        self.warnings = warnings


@dataclass(frozen=True, slots=True)
class _PreparedConversationMember:
    archive: zipfile.ZipFile
    info: zipfile.ZipInfo
    source: SourceMemberRef


class ArchivePayloadStream:
    """Open one export, preflight metadata, then yield conversations exactly once.

    The outer source file is opened once: its SHA-256 is computed from that file
    object, rewound, and the same handle backs the outer ZipFile used for parsing.
    Nested recognized conversation bundles are spooled once and kept alive until
    the stream closes.
    """

    def __init__(self, path: Path, limits: ResourceLimits) -> None:
        self.path = Path(path)
        self.limits = limits
        self.state = _InspectionState(limits=limits)
        self.archive_sha256 = ""
        self.byte_size = 0
        self.conversation_count = 0
        self._source = None
        self._outer: zipfile.ZipFile | None = None
        self._nested_archives: list[zipfile.ZipFile] = []
        self._spools: list[object] = []
        self._prepared: list[_PreparedConversationMember] = []
        self._opened = False
        self._iterated = False

    @property
    def member_refs(self) -> tuple[SourceMemberRef, ...]:
        return tuple(self.state.member_refs)

    @property
    def member_names(self) -> tuple[str, ...]:
        return tuple(self.state.member_names)

    @property
    def warnings(self) -> tuple[WarningRecord, ...]:
        return tuple(self.state.warnings)

    def _raise_blocked(self, message: str = "Archive is blocked") -> None:
        raise ArchiveBlockedError(message, self.warnings)

    def _prepare_zip(
        self,
        archive: zipfile.ZipFile,
        *,
        prefix: str,
        depth: int,
        entry_path_prefix: tuple[int, ...],
    ) -> None:
        entries = [
            (entry_index, info)
            for entry_index, info in enumerate(archive.infolist())
            if not info.is_dir()
        ]
        self.state.archive_entries_seen += len(entries)
        if self.state.archive_entries_seen > self.limits.max_archive_entries:
            self.state.block(
                "ARCHIVE_ENTRY_LIMIT",
                "Archive entry count exceeds the configured limit.",
                source=prefix or None,
            )
            self._raise_blocked()

        for _, info in entries:
            if not _is_safe_member_path(info.filename):
                self.state.block(
                    "UNSAFE_ARCHIVE_PATH",
                    "Archive contains an unsafe member path.",
                    source=_logical_name(prefix, info.filename),
                )
                self._raise_blocked()

        conversation_entries = [
            (entry_index, info)
            for entry_index, info in entries
            if _candidate_number(info.filename) is not None
        ]
        conversation_entries.sort(key=lambda item: _candidate_sort_key(item[1]))

        names: dict[str, list[tuple[int, zipfile.ZipInfo]]] = {}
        shards: dict[int, list[tuple[int, zipfile.ZipInfo]]] = {}
        for item in conversation_entries:
            entry_index, info = item
            normalized_name = info.filename.replace("\\", "/").casefold()
            names.setdefault(normalized_name, []).append(item)
            shard_index = _candidate_number(info.filename)
            assert shard_index is not None
            shards.setdefault(shard_index, []).append(item)

        for duplicates in names.values():
            if len(duplicates) > 1:
                self.state.warn(
                    "DUPLICATE_CONVERSATION_MEMBER_NAME",
                    "Conversation archive contains duplicate source member names; provenance remains entry-specific.",
                    source=_logical_name(prefix, duplicates[0][1].filename),
                )
        for duplicate_shard in shards.values():
            distinct_names = {
                info.filename.replace("\\", "/").casefold()
                for _, info in duplicate_shard
            }
            if len(distinct_names) > 1:
                self.state.warn(
                    "DUPLICATE_CONVERSATION_SHARD_INDEX",
                    "Multiple conversation members resolve to the same numeric shard index.",
                    source=prefix or None,
                )

        for entry_index, info in conversation_entries:
            logical = _logical_name(prefix, info.filename)
            if not _check_compression(info, logical_name=logical, state=self.state):
                self._raise_blocked()
            self.state.relevant_uncompressed_bytes += info.file_size
            if self.state.relevant_uncompressed_bytes > self.limits.max_relevant_uncompressed_bytes:
                self.state.block(
                    "RELEVANT_SIZE_LIMIT",
                    "Relevant conversation data exceeds the configured uncompressed-size limit.",
                    source=logical,
                )
                self._raise_blocked()
            source = SourceMemberRef(
                logical_name=logical,
                nested_path=prefix,
                member_size=info.file_size,
                compressed_size=info.compress_size,
                entry_path=entry_path_prefix + (entry_index,),
            )
            self.state.member_names.append(logical)
            self.state.member_refs.append(source)
            self._prepared.append(_PreparedConversationMember(archive, info, source))

        nested_entries = sorted(
            (item for item in entries if _is_conversation_bundle(item[1].filename)),
            key=lambda item: (item[1].filename.casefold(), item[0]),
        )
        for entry_index, info in nested_entries:
            nested_depth = depth + 1
            logical = _logical_name(prefix, info.filename)
            if nested_depth > self.limits.max_nested_depth:
                self.state.block(
                    "NESTED_DEPTH_LIMIT",
                    "Nested conversation archive exceeds the configured depth limit.",
                    source=logical,
                )
                self._raise_blocked()
            spool = _spool_nested_zip(
                archive,
                info,
                logical_name=logical,
                state=self.state,
            )
            if spool is None:
                self._raise_blocked()
            self._spools.append(spool)
            try:
                nested = zipfile.ZipFile(spool, "r")
            except zipfile.BadZipFile as exc:
                self.state.block(
                    "INVALID_NESTED_ZIP",
                    "Recognized nested conversation bundle is not a valid ZIP archive.",
                    source=logical,
                )
                raise ArchiveBlockedError(
                    "Recognized nested conversation bundle is not a valid ZIP archive.",
                    self.warnings,
                ) from exc
            self._nested_archives.append(nested)
            self._prepare_zip(
                nested,
                prefix=logical,
                depth=nested_depth,
                entry_path_prefix=entry_path_prefix + (entry_index,),
            )

    def open(self) -> "ArchivePayloadStream":
        if self._opened:
            return self
        try:
            self._source = self.path.open("rb")
            try:
                self.byte_size = os.fstat(self._source.fileno()).st_size
            except (AttributeError, OSError):
                current = self._source.tell()
                self._source.seek(0, 2)
                self.byte_size = self._source.tell()
                self._source.seek(current)
            self.archive_sha256 = _stream_sha256(self._source)
            self._source.seek(0)
            self._outer = zipfile.ZipFile(self._source, "r")
            self._prepare_zip(
                self._outer,
                prefix="",
                depth=0,
                entry_path_prefix=(),
            )
            if not self._prepared:
                self.state.block(
                    "NO_CONVERSATION_JSON",
                    "No supported conversation JSON member was found.",
                )
                self._raise_blocked()
            self._opened = True
            return self
        except ArchiveBlockedError:
            self.close()
            raise
        except (OSError, zipfile.BadZipFile) as exc:
            self.state.block(
                "UNREADABLE_ZIP",
                f"Unreadable ZIP archive: {exc.__class__.__name__}",
            )
            self.close()
            self._raise_blocked("Unreadable ZIP archive")

    def iter_payloads(self):
        if not self._opened:
            raise RuntimeError("Archive payload stream is not open")
        if self._iterated:
            raise RuntimeError("Archive payload stream can only be iterated once")
        self._iterated = True
        for prepared in self._prepared:
            try:
                with prepared.archive.open(prepared.info, "r") as member:
                    for index, value in enumerate(
                        iter_strict_json_array(
                            member,
                            max_value_bytes=self.limits.max_conversation_bytes,
                        )
                    ):
                        if not _looks_like_conversation(value):
                            self.state.block(
                                "INVALID_CONVERSATION_RECORD",
                                "Conversation array item does not have the required object shape.",
                                source=f"{prepared.source.logical_name}#{index}",
                            )
                            self._raise_blocked()
                        self.conversation_count += 1
                        yield ConversationPayload(
                            raw=value,
                            source=prepared.source,
                            record_index=index,
                        )
            except StrictJSONError as exc:
                self.state.block(
                    "INVALID_CONVERSATION_JSON",
                    str(exc),
                    source=prepared.source.logical_name,
                )
                self._raise_blocked("Invalid conversation JSON")
            except (OSError, RuntimeError, NotImplementedError, zipfile.BadZipFile) as exc:
                self.state.block(
                    "UNREADABLE_CONVERSATION_MEMBER",
                    f"Conversation member could not be read: {exc.__class__.__name__}",
                    source=prepared.source.logical_name,
                )
                self._raise_blocked("Unreadable conversation member")

    def close(self) -> None:
        for nested in reversed(self._nested_archives):
            try:
                nested.close()
            except Exception:
                pass
        self._nested_archives.clear()
        for spool in reversed(self._spools):
            try:
                spool.close()
            except Exception:
                pass
        self._spools.clear()
        if self._outer is not None:
            try:
                self._outer.close()
            except Exception:
                pass
            self._outer = None
        if self._source is not None:
            try:
                self._source.close()
            except Exception:
                pass
            self._source = None
        self._opened = False

    def __enter__(self) -> "ArchivePayloadStream":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False


def open_archive_payload_stream(path: Path, limits: ResourceLimits) -> ArchivePayloadStream:
    return ArchivePayloadStream(path, limits)
