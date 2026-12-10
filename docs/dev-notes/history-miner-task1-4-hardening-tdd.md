# History Miner Task 1–4 Hardening — TDD Evidence

Plan/spec basis: R4.

Baseline command from repo root:

```bash
cd history-miner
PYTHONPATH="$PWD/scripts" python -m unittest discover -s tests -t . -v
```

Baseline before hardening: **23/23 PASS** on CPython 3.13.5.

> Historical note: the earlier Task 1–4 status artifact used a discovery command without `-t .`; that command is not reproducible from a clean checkout because `tests.helpers` is then not importable as package `tests`. This document records the corrected canonical command. It does not fabricate missing historical RED logs for the original Task 1–4 work.

## H1 — canonical conversation ID

RED:

```bash
PYTHONPATH="$PWD/scripts" python -m unittest \
  tests.test_archive.DirectArchiveTests.test_conversation_record_requires_nonempty_string_id -v
```

Observed RED: 3 subtests failed because `None`, empty string, and integer IDs all produced `READY` instead of `BLOCKED`.

GREEN: same test passed after requiring a non-empty string `id` in the conversation shape check.

Full suite after fix: **24/24 PASS**.

Commit: `76ab61b fix: require canonical conversation ids`

## H2 — duplicate ZIP-entry provenance

RED:

```bash
PYTHONPATH="$PWD/scripts" python -m unittest \
  tests.test_archive.DirectArchiveTests.test_duplicate_member_names_have_distinct_source_entry_identity \
  tests.test_archive.DirectArchiveTests.test_duplicate_numeric_shard_index_is_diagnosed -v
```

Observed RED: both tests failed because duplicate member/shard conditions returned `READY` with no provenance warning/entry identity.

GREEN:
- each conversation source member now has a central-directory `entry_path`;
- duplicate exact member names are retained as separate source entries and warned;
- distinct names resolving to the same numeric shard index are warned.

Full suite after fix: **26/26 PASS**.

Commit: `0761f14 fix: preserve duplicate archive provenance`

## H3 — nested conversation-bundle false positives

RED:

```bash
PYTHONPATH="$PWD/scripts" python -m unittest \
  tests.test_archive.ArchiveSafetyTests.test_unrelated_conversation_named_zip_is_not_treated_as_export_bundle \
  tests.test_archive.ArchiveSafetyTests.test_recognized_nested_bundle_invalid_zip_blocks -v
```

Observed RED: an unrelated `my-conversation-notes.zip` caused an otherwise valid export to become `BLOCKED`. The recognized invalid bundle regression already passed.

GREEN: nested parsing now recognizes only the deliberately supported bundle-name patterns used by the R4 compatibility contract/tests.

Full suite after fix: **28/28 PASS**.

Commit: `b2e084a fix: narrow nested conversation bundle detection`

## H4 — strict JSON whitespace

RED:

```bash
PYTHONPATH="$PWD/scripts" python -m unittest \
  tests.test_jsonstream.StrictJSONStreamTests.test_non_json_unicode_whitespace_is_rejected -v
```

Observed RED: NBSP (`U+00A0`) before a value and after the top-level array was accepted because Python `str.isspace()`/`strip()` is broader than the JSON grammar.

GREEN: only JSON whitespace (`SP`, `TAB`, `CR`, `LF`) is accepted; other Unicode whitespace raises `StrictJSONError`.

Full suite after fix: **29/29 PASS**.

Commit: `bc6da0b fix: enforce JSON whitespace grammar`

## H5 — source hash bound to parsed bytes

RED:

```bash
PYTHONPATH="$PWD/scripts" python -m unittest \
  tests.test_archive.DirectArchiveTests.test_hash_and_parse_use_the_same_open_source_handle -v
```

Observed RED: a test replacement between hash-close and parse-open yielded hash for the original archive but parsed 2 replacement conversations (`expected 1, got 2`).

GREEN: inspection now opens the source once, streams SHA-256, seeks to zero, and parses the same open handle.

Full suite after fix: **30/30 PASS**.

Commit: `bd00756 fix: bind source hash to parsed bytes`

## Execution ruling

The isolated clone had no Git author identity, so the sandbox repository was configured **locally only** with:

```text
user.name = History Miner TDD
user.email = history-miner@local.invalid
```

No global/user Git configuration was changed. Cost if wrong: commit metadata in this disposable/dev artifact would need rewriting; source/runtime behavior is unaffected.
