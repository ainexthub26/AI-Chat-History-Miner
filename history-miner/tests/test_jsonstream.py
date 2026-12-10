from __future__ import annotations

import io
import unittest

from history_miner_core.jsonstream import StrictJSONError, iter_strict_json_array


class TrackingBytesIO(io.BytesIO):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        chunk = super().read(size)
        self.bytes_read += len(chunk)
        return chunk


class StrictJSONStreamTests(unittest.TestCase):
    def test_tiny_chunks_yield_multiple_values(self):
        raw = b'[{"id":"c1"},{"id":"c2"},{"id":"c3"}]'
        values = list(iter_strict_json_array(io.BytesIO(raw), chunk_bytes=7))
        self.assertEqual([v["id"] for v in values], ["c1", "c2", "c3"])

    def test_first_value_is_yielded_before_entire_stream_is_read(self):
        raw = (
            b'[{"id":"first","text":"small"},'
            + b'{"id":"second","text":"'
            + (b'x' * 4000)
            + b'"}]'
        )
        stream = TrackingBytesIO(raw)
        iterator = iter_strict_json_array(stream, chunk_bytes=32)
        first = next(iterator)
        self.assertEqual(first["id"], "first")
        self.assertLess(stream.bytes_read, len(raw))

    def test_duplicate_object_key_is_rejected(self):
        raw = b'[{"id":"c1","id":"c2"}]'
        with self.assertRaisesRegex(StrictJSONError, "duplicate key"):
            list(iter_strict_json_array(io.BytesIO(raw), chunk_bytes=8))

    def test_non_finite_numbers_are_rejected(self):
        for token in (b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(token=token):
                raw = b'[{"value":' + token + b'}]'
                with self.assertRaisesRegex(StrictJSONError, "non-finite"):
                    list(iter_strict_json_array(io.BytesIO(raw), chunk_bytes=5))

    def test_invalid_utf8_is_rejected(self):
        raw = b'[{"text":"\xff"}]'
        with self.assertRaisesRegex(StrictJSONError, "UTF-8"):
            list(iter_strict_json_array(io.BytesIO(raw), chunk_bytes=4))

    def test_trailing_non_whitespace_is_rejected(self):
        raw = b'[{"id":"c1"}] trailing'
        with self.assertRaisesRegex(StrictJSONError, "trailing"):
            list(iter_strict_json_array(io.BytesIO(raw), chunk_bytes=8))

    def test_oversized_single_value_is_rejected_before_reading_whole_stream(self):
        raw = b'[{"text":"' + (b'x' * 4096) + b'"}]'
        stream = TrackingBytesIO(raw)
        with self.assertRaisesRegex(StrictJSONError, "maximum value size"):
            list(
                iter_strict_json_array(
                    stream,
                    chunk_bytes=32,
                    max_value_bytes=128,
                )
            )
        self.assertLess(stream.bytes_read, len(raw))
        self.assertLessEqual(stream.bytes_read, 192)

    def test_non_json_unicode_whitespace_is_rejected(self):
        cases = (
            b'[\xc2\xa0{"id":"c1"}]',
            b'[{"id":"c1"}]\xc2\xa0',
        )
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(StrictJSONError, "non-JSON whitespace"):
                    list(iter_strict_json_array(io.BytesIO(raw), chunk_bytes=4))

    def test_top_level_must_be_array(self):
        raw = b'{"id":"c1"}'
        with self.assertRaisesRegex(StrictJSONError, "top-level JSON array"):
            list(iter_strict_json_array(io.BytesIO(raw), chunk_bytes=8))


if __name__ == "__main__":
    unittest.main()
