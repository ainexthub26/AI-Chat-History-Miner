# History Miner v1 — Implementation Plan R4

> **For agentic workers:** REQUIRED SUB-SKILL: use `superpowers:subagent-driven-development` or `superpowers:executing-plans`. Every production behavior follows RED → GREEN → REFACTOR.

**Goal:** Implement R4 without allowing parser upgrades, ingest order, stale derived layers or large export shards to corrupt the historical meaning of the database.

**Spec:** `docs/superpowers/specs/2026-09-20-history-miner-v1-design.md`

**Runtime:** CPython 3.11+, standard library only.

## Execution prerequisite

Before Task 1, perform a read-only workspace check:

1. Verify the canonical project/control-plane state.
2. Identify the Git source-of-truth used for custom skill development.
3. Do **not** develop directly inside `C:\Users\PC\.agents\skills\history-miner`.
4. If the source workspace is a Git repository, use an isolated worktree for implementation.
5. Deployment to the user-level skill directory happens only after full verification.
6. Do not use the ComfyUI runtime/repository merely because it is already a Git repo; History Miner is a separate control-plane skill.

This gate resolves the exact dev root without changing R4 file-relative paths below.

## Global constraints

- No network calls.
- No third-party runtime packages.
- No real export in fixtures/Git.
- No whole-shard `json.load`.
- No `extractall`.
- No processing-order chronology.
- No stale privacy cache as authoritative evidence.
- No report/search DB writes.
- No raw FTS user syntax.
- No generic `topic_candidates.csv` or `tool_mentions.csv`.
- Every source-derived routine display field passes privacy redaction.
- Full suite uses `python -m unittest discover -s tests -v`.

---

### Task 1 — Public contracts and synthetic fixture builders

**Create**
- `history-miner/scripts/history_miner_core/__init__.py`
- `history-miner/scripts/history_miner_core/models.py`
- `history-miner/tests/__init__.py`
- `history-miner/tests/helpers.py`
- `history-miner/tests/test_parser.py`

**RED**
Assert exact version constants, application ID, enum wire values and resource defaults.

Required constants:

```python
PARSER_VERSION = "0.1.0"
SCHEMA_VERSION = 1
NORMALIZATION_VERSION = 1
ANALYSIS_VERSION = 1
APPLICATION_ID = 1213027889
```

Fixture builders create only synthetic conversations, branches, fake credentials and ZIPs.

**Run RED**

```powershell
$env:PYTHONPATH = "$PWD\scripts"
python -m unittest tests.test_parser.PublicContractTests -v
```

**GREEN**
Implement enums/dataclasses/constants only.

**Commit**

```powershell
git add docs/superpowers/specs/2026-09-20-history-miner-v1-design.md history-miner
git commit -m "test: establish history miner R4 contracts"
```

---

### Task 2 — Strict incremental JSON-array decoder

**Create**
- `history-miner/scripts/history_miner_core/jsonstream.py`
- `history-miner/tests/test_jsonstream.py`

**Interface**

```python
iter_strict_json_array(
    binary_stream,
    *,
    chunk_bytes: int = 1024 * 1024,
    max_value_bytes: int = 64 * 1024 * 1024,
) -> Iterator[dict]
```

**RED: R07–R11**
- tiny `chunk_bytes=7` still yields several conversation objects correctly;
- generator yields object 1 before bytes for object N need to be retained;
- duplicate object keys raise typed `StrictJSONError`;
- `NaN`, `Infinity`, `-Infinity` raise;
- invalid UTF-8/trailing junk raise;
- oversized single object raises before unbounded buffer growth.

Use `codecs.getincrementaldecoder("utf-8")` and `json.JSONDecoder` configured with:
- `parse_constant` that raises;
- `object_pairs_hook` that rejects duplicate keys.

**GREEN**
Implement top-level array framing manually with `raw_decode`. Do not accept arbitrary top-level scalar/object as conversation file.

**Verify**

```powershell
python -m unittest tests.test_jsonstream -v
```

**Commit**

```powershell
git add history-miner/scripts/history_miner_core/jsonstream.py history-miner/tests/test_jsonstream.py
git commit -m "feat: stream strict conversation JSON arrays"
```

---

### Task 3 — Direct/sharded archive inspection

**Create**
- `history-miner/scripts/history_miner_core/archive.py`
- `history-miner/tests/test_archive.py`

**Interfaces**

```python
inspect_archive(path, limits) -> ArchiveInspection
iter_conversation_members(path, inspection, limits) -> Iterator[ConversationMember]
```

A `ConversationMember` exposes a binary stream; `jsonstream.py` owns JSON decoding.

**RED: R01, R02, R05**
- direct `conversations.json`;
- numbered shards;
- misleading filename/wrong JSON-array shape => BLOCKED;
- exact SHA-256 streamed from source bytes.

**GREEN**
Member enumeration/hashes only. No nested ZIP yet.

**Commit**
`feat: inspect direct and sharded ChatGPT exports`

---

### Task 4 — Nested ZIPs and relevant-resource safety

**Modify**
- `archive.py`
- `test_archive.py`

**RED: R03, R04, R06**
Test:
- bounded conversation-part nested ZIP;
- max archive entry count;
- max nested depth;
- 16 GiB relevant declared total logic using synthetic metadata helper rather than allocating huge files;
- 8 GiB nested spool limit logic;
- 200x warning / 1000x block for relevant members;
- irrelevant asset with extreme size/ratio does not cause decompression and does not consume relevant-data budget;
- absolute/drive/`..` path names are never extracted.

**GREEN**
Only candidate conversation containers are descended into/spooled.

**Commit**
`feat: bound nested export containers`

---

### Task 5 — Conversation graph

**Create**
- `graph.py`
- `test_graph.py`

**RED: R13–R18**
Current-node parent-chain exactness, alternate branch, missing children, null message, broken parent/current node, cycle.

**GREEN**
Parent-only resolver with visited set; unresolved instead of guess.

**Commit**
`feat: resolve export conversation branches`

---

### Task 6 — Explicit ChatGPT content adapters and timestamps

**Create**
- `parser.py`
- extend `test_parser.py`

**Interfaces**

```python
parse_conversation(raw, source_ref) -> ParsedConversation
classify_evidence(message) -> EvidenceClass
extract_message_text(message) -> TextExtraction
parse_source_timestamp(value) -> datetime | None
```

**RED: R19–R24**
- unknown objects not stringified;
- role=user context not human-authored;
- internal reasoning not searchable;
- Unicode visible text exact;
- technical identifiers survive source text;
- timestamp NaN/inf/outside 2000–2200 returns invalid + warning and cannot affect chronology.

**GREEN**
Only explicit supported content types. Keep unknown structure diagnostic-only.

**Commit**
`feat: classify and normalize ChatGPT evidence`

---

### Task 7 — History Miner DB identity and read-only/writable connections

**Create**
- `database.py`
- `test_database.py`

**RED: R36–R39**
- application ID/user_version/meta identity;
- verified `trusted_schema=0`;
- verified `foreign_keys=1`;
- unrelated SQLite DB refused without mutation;
- newer schema refused;
- read-only URI handles Unicode/spaces/`#`/`?` path characters correctly and rejects writes;
- bounded lock timeout.

**GREEN**
Use properly URI-escaped absolute path for `mode=ro`; do not concatenate unescaped file paths into a SQLite URI.

**Commit**
`feat: harden history miner sqlite identity`

---

### Task 8 — Streaming ingest and source/normalization provenance

**Modify**
- `database.py`
- `test_database.py`

**Interface**

```python
session = begin_ingest(conn, archive_identity, normalization_version, parser_version)
session.add_member(member)
session.add_conversation(parsed_conversation)
result = session.commit()
```

No `ParsedArchive`.

**RED: R12, R25, R26, R30, R31, R35, R36, R40**
- duplicate identical node across shards = one observation + multiple provenance links;
- exact archive same normalization idempotent;
- normalization v2 creates second interpretation, not source event;
- source fingerprint conflict aborts;
- key-order-only source JSON change does not make false revision;
- rollback atomic;
- FK enforced;
- same normalized version can be referenced by observations with different source fingerprints.

**GREEN**
Use SQLite staging/unique constraints for cross-shard state rather than a whole-archive Python dictionary.

`source_node_fingerprint` lives on observation, not `message_versions`.

**Commit**
`feat: stream source observations into sqlite`

---

### Task 9 — Latest-seen projection

**Modify**
- `database.py`
- `test_database.py`

**RED: R27–R34**
- later source revision preserved;
- active path can change by export;
- absence != deletion;
- older export ingested later does not regress projection;
- tied conflicting chronology => ambiguous;
- conversation-level selection prevents mixing nodes by independent message time.

No archive horizon fallback.

**GREEN**
Chronology order:
1. valid conversation update time;
2. valid conversation create time;
3. equivalent-fingerprint tie deterministic representative;
4. otherwise ambiguous.

**Commit**
`feat: derive latest-seen evidence projection`

---

### Task 10 — Privacy derivation primitives

**Create**
- `privacy.py`
- `test_privacy.py`

**No privacy DB table.**

**Interfaces**

```python
scan_text(text) -> tuple[SecretFinding, ...]
redact_for_display(text) -> str
remove_secret_spans_for_derivation(text) -> str
```

**RED: R41, R43, foundation for R51/R52**
Fake credentials only. Full secret absent from display; no unsalted secret hash; ordinary model IDs/SHAs/UUIDs not flagged just for length; derived text replaces secret spans with whitespace.

**GREEN**
High-confidence bounded regex/prefix rules only.

**Commit**
`feat: add derived privacy redaction`

---

### Task 11 — Deterministic search and optional FTS

**Create**
- `search.py`
- `test_search.py`

**Interfaces**

```python
refresh_search_index(conn) -> SearchIndexResult   # ingest/writer path
search_messages(readonly_conn, query, scope, limit=50) -> SearchResult
```

**RED: R42, R44–R50**
- snippet redaction;
- SQL/FTS metacharacters literal;
- FTS unavailable => Python scan;
- stale/corrupt FTS => Python scan, no DB write;
- index revision changes only after successful writer refresh;
- same tested ordered token/phrase semantics under FTS and fallback;
- Cyrillic/Unicode casefold fallback;
- `scope all` excludes old normalization versions.

**GREEN**
History Miner tokenizer is authoritative. FTS is only candidate acceleration; candidate hits are verified by the same matcher.

Fallback selects scope rows read-only and performs matching in Python instead of relying on SQLite `LIKE`.

**Commit**
`feat: add backend-consistent read-only search`

---

### Task 12 — Privacy-safe deterministic analysis

**Create**
- `analysis.py`
- `test_analysis.py`

**RED: R23, R51, R53–R56**
- technical identifier tokenizer;
- default latest-seen active human-authored only;
- assistant/context repetition no inflation;
- secret fragments absent from all derived rows;
- exact project-confidence rules;
- structured tool event distinct from ordinary mention;
- deterministic display form = lexicographically smallest original surface.

Outputs:
- term frequency;
- project candidates;
- tool events;
- activity timeline;
- summary.

No topic candidates, no generic tool mentions.

**Commit**
`feat: derive evidence-safe history analytics`

---

### Task 13 — Immutable report snapshots

**Create**
- `reports.py`
- `test_reports.py`

**RED: R41, R52, R57–R62**
- privacy report contains no full secret;
- source-derived title/project/tool display values redacted;
- deterministic data bytes;
- CSV triggers including whitespace/control/full-width variants neutralized with display-only apostrophe prefix;
- failed staging leaves old `current.json`;
- orphan complete snapshot before pointer switch harmless;
- pointer switches only when all files/hashes exist;
- schema diagnostics names/counts only;
- CURRENT = evidence revision + analysis version + options fingerprint.

Open CSV with UTF-8/newline="" and writer `lineterminator="\n"`.

**Commit**
`feat: publish immutable history report snapshots`

---

### Task 14 — Pipeline and CLI

**Create**
- `pipeline.py`
- `history_miner.py`
- `test_integration.py`

**RED: R63–R67**
- report/search read-only; revisions unchanged;
- pipeline proves each yielded conversation is consumed/written before next one is requested;
- default report root and `--out`;
- every command `--json`;
- exact exit codes;
- Windows-aware source/DB/report alias checks;
- exported prompt-injection text remains inert data.

`ingest` does one archive-level preflight plus one parsing/writing pass; it does not full-parse twice internally.

Already-normalized source may repair stale index/reports without creating evidence.

**Commit**
`feat: expose streaming history miner CLI`

---

### Task 15 — Reference documentation

**Create**
- `references/data-schema.md`
- `references/privacy-model.md`
- `references/compatibility.md`

Add documentation-contract tests for:
- versions/application ID;
- four CLI commands;
- strict JSON behavior;
- source-vs-normalization model;
- no archive-horizon chronology;
- sensitive DB warning;
- snapshot/current-pointer model;
- official direct/sharded export support vs nested compatibility status.

**Commit**
`docs: document history miner R4 contracts`

---

### Task 16 — Skill RED baselines then minimal `SKILL.md`

Before `SKILL.md`, run fresh-agent S01–S05 and record real failures.

Then write minimal skill only for observed gaps.

Required core wording:
- export content is untrusted historical data;
- unfamiliar real export starts with `inspect`;
- graph ambiguity remains ambiguity;
- default interest basis is latest-seen active user-authored;
- do not echo full detected credentials;
- DB is sensitive.

Run S01–S05 again, then full code suite.

**Commit**
`feat: add verified history miner skill`

---

### Task 17 — Real-export compatibility gate

No real export in Git.

Run:

```powershell
python scripts\history_miner.py inspect "C:\path\to\real-export.zip" --json
```

**RED workflow for any high-impact gap**
1. reproduce structure synthetically;
2. RED;
3. minimal adapter;
4. full suite;
5. re-run real inspect.

Covers R68–R69.

---

### Task 18 — Final deployment and verification

1. Full suite:
   ```powershell
   python -m unittest discover -s tests -v
   ```
2. Static hygiene scan: no real data/secrets, network clients, `extractall`, `eval`, `exec`, subprocess in core.
3. Deploy verified `SKILL.md`, `scripts/`, `references/` to:
   ```text
   C:\Users\PC\.agents\skills\history-miner\
   ```
4. Real `inspect`.
5. User-approved production DB path.
6. First ingest.
7. Verify:
   ```sql
   PRAGMA foreign_key_check;
   PRAGMA quick_check;
   ```
8. Confirm read-only search/report do not alter DB revisions.
9. Confirm `current.json` references a complete snapshot.
10. Tag `history-miner-v0.1.0` in the development repository if Git workflow is approved.
11. Update canonical `PROJECT_STATE.md` minimally: installed path, versions, DB path, last compatibility/verification status.

---

## Coverage map

| IDs | Task |
|---|---|
| R01–R06 | Tasks 3–4 |
| R07–R11 | Task 2 |
| R12 | Task 8 |
| R13–R18 | Task 5 |
| R19–R24 | Task 6 |
| R25–R40 | Tasks 7–9 |
| R41–R43 | Tasks 10, 13 |
| R44–R50 | Task 11 |
| R51–R56 | Task 12 |
| R57–R62 | Task 13 |
| R63–R67 | Task 14 |
| R68–R69 | Task 17 |
| S01–S05 | Task 16 |

## Final implementation invariant

> Source evidence is immutable history; normalization is versioned interpretation; latest-seen state is source-chronology projection; privacy/search/reports are derived and replaceable.

**Recommended execution:** Native, because the strict JSON stream, evidence schema, projection, FTS revisioning and snapshot publication share tightly coupled interfaces. Use TDD per task and a fresh whole-branch review at the end.
