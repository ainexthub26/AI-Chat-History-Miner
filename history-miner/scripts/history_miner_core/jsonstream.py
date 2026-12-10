from __future__ import annotations

import codecs
import json
from collections.abc import Iterator
from typing import Any, BinaryIO


class StrictJSONError(ValueError):
    """Raised when conversation JSON violates the strict evidence contract."""


_JSON_WHITESPACE = " \t\r\n"


def _reject_constant(token: str) -> None:
    raise StrictJSONError(f"non-finite JSON number is not allowed: {token}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise StrictJSONError(f"duplicate key is not allowed: {key!r}")
        result[key] = value
    return result


def iter_strict_json_array(
    binary_stream: BinaryIO,
    *,
    chunk_bytes: int = 1024 * 1024,
    max_value_bytes: int = 64 * 1024 * 1024,
) -> Iterator[dict[str, Any]]:
    """Yield values from a strict UTF-8 top-level JSON array incrementally.

    The function keeps only the unconsumed portion of the current value in the
    decoded buffer. JSON extensions that would silently alter evidence are
    rejected: duplicate object keys and non-finite numeric constants.
    """
    if chunk_bytes <= 0:
        raise ValueError("chunk_bytes must be positive")
    if max_value_bytes <= 0:
        raise ValueError("max_value_bytes must be positive")

    utf8 = codecs.getincrementaldecoder("utf-8")("strict")
    decoder = json.JSONDecoder(
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
    )

    buffer = ""
    index = 0
    eof = False

    def read_more() -> bool:
        nonlocal buffer, eof
        if eof:
            return False
        chunk = binary_stream.read(chunk_bytes)
        try:
            if chunk:
                buffer += utf8.decode(chunk, final=False)
                return True
            buffer += utf8.decode(b"", final=True)
        except UnicodeDecodeError as exc:
            raise StrictJSONError("invalid UTF-8 in conversation JSON") from exc
        eof = True
        return False

    def ensure_character() -> bool:
        nonlocal index
        while index >= len(buffer) and not eof:
            read_more()
        return index < len(buffer)

    def skip_whitespace() -> None:
        nonlocal index
        while True:
            while index < len(buffer) and buffer[index] in _JSON_WHITESPACE:
                index += 1
            if index < len(buffer):
                if buffer[index].isspace():
                    raise StrictJSONError("non-JSON whitespace is not allowed")
                return
            if eof:
                return
            read_more()

    # Find and validate the opening array bracket.
    skip_whitespace()
    if not ensure_character() or buffer[index] != "[":
        raise StrictJSONError("conversation payload must be a top-level JSON array")
    index += 1

    expect_value = True
    after_comma = False

    while True:
        skip_whitespace()
        if not ensure_character():
            raise StrictJSONError("malformed JSON array: unexpected end of input")

        if expect_value:
            if buffer[index] == "]":
                if after_comma:
                    raise StrictJSONError("malformed JSON array: trailing comma")
                index += 1
                break

            value_start = index
            while True:
                try:
                    value, value_end = decoder.raw_decode(buffer, value_start)
                except StrictJSONError:
                    raise
                except json.JSONDecodeError as exc:
                    pending = buffer[value_start:].encode("utf-8")
                    if len(pending) > max_value_bytes:
                        raise StrictJSONError(
                            "JSON conversation exceeds maximum value size"
                        ) from exc
                    if eof:
                        raise StrictJSONError("malformed JSON conversation value") from exc
                    read_more()
                    continue

                source_size = len(buffer[value_start:value_end].encode("utf-8"))
                if source_size > max_value_bytes:
                    raise StrictJSONError("JSON conversation exceeds maximum value size")

                index = value_end
                # Compact before yielding so already-consumed data cannot accumulate.
                buffer = buffer[index:]
                index = 0
                expect_value = False
                after_comma = False
                yield value
                break
        else:
            if buffer[index] == ",":
                index += 1
                expect_value = True
                after_comma = True
                if index:
                    buffer = buffer[index:]
                    index = 0
                continue
            if buffer[index] == "]":
                index += 1
                break
            raise StrictJSONError("malformed JSON array: expected ',' or ']'")

    # The closing bracket is final except for whitespace.
    trailing = buffer[index:]
    for character in trailing:
        if character in _JSON_WHITESPACE:
            continue
        if character.isspace():
            raise StrictJSONError("non-JSON whitespace is not allowed")
        raise StrictJSONError("trailing non-whitespace after top-level JSON array")

    while not eof:
        chunk = binary_stream.read(chunk_bytes)
        try:
            if chunk:
                text = utf8.decode(chunk, final=False)
            else:
                text = utf8.decode(b"", final=True)
                eof = True
            for character in text:
                if character in _JSON_WHITESPACE:
                    continue
                if character.isspace():
                    raise StrictJSONError("non-JSON whitespace is not allowed")
                raise StrictJSONError(
                    "trailing non-whitespace after top-level JSON array"
                )
        except UnicodeDecodeError as exc:
            raise StrictJSONError("invalid UTF-8 in conversation JSON") from exc
