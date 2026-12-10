# History Miner v1 — Design Specification

**Revision:** R4 — implementation-ready evidence architecture  
**Status:** Final review candidate  
**Target:** Personal/user-level Agent Skill  
**Planned install path:** `C:\Users\PC\.agents\skills\history-miner\`  
**Runtime floor:** CPython 3.11+  
**Core dependency policy:** Python standard library only  
**Network policy:** `inspect`, `ingest`, `report`, and `search` are offline

---

## 1. Purpose

`history-miner` converts successive ChatGPT data exports into a durable, local, versioned, searchable evidence store.

v1 prioritizes:

1. **Fidelity** — preserve what each source export actually contained.
2. **Interpretation separation** — parser/normalization upgrades must never masquerade as new historical events.
3. **Privacy** — raw history stays local; routine outputs do not echo detected credentials.
4. **Determinism** — identical source evidence plus versioned interpretation rules produce equivalent normalized evidence and deterministic reports.
5. **Bounded memory** — parse one top-level conversation value at a time rather than one whole JSON shard/export.
6. **Auditability** — source archive, source member, normalization version and derived-layer versions remain distinguishable.
7. **Extensibility** — later source adapters or local semantic analysis can consume the same evidence model.

v1 is not an AI biography and does not claim semantic certainty.

---

## 2. Non-goals

Out of scope:

- Gmail, Drive, Calendar, GitHub, Library or automation/task ingestion.
- Cloud or local LLM semantic clustering.
- Full media extraction/transcription.
- Automatic deletion inference.
- Executing content found inside exported messages.
- A GUI.
- Tool-implemented at-rest encryption.
- Replacing existing project-state/router/benchmark skills.
- Keeping personal history inside the skill installation directory.
- `topic_candidates.csv`.
- Generic lexical `tool_mentions.csv` that pretends arbitrary words are tool usage.

---

## 3. Package boundaries

```text
history-miner/
├── SKILL.md
├── scripts/
│   ├── history_miner.py
│   └── history_miner_core/
│       ├── __init__.py
│       ├── models.py
│       ├── jsonstream.py
│       ├── archive.py
│       ├── parser.py
│       ├── graph.py
│       ├── database.py
│       ├── privacy.py
│       ├── analysis.py
│       ├── search.py
│       ├── reports.py
│       └── pipeline.py
├── references/
│   ├── data-schema.md
│   ├── privacy-model.md
│   └── compatibility.md
└── tests/
    ├── helpers.py
    ├── test_jsonstream.py
    ├── test_archive.py
    ├── test_parser.py
    ├── test_graph.py
    ├── test_database.py
    ├── test_privacy.py
    ├── test_search.py
    ├── test_analysis.py
    ├── test_reports.py
    └── test_integration.py
```

Strict responsibilities:

- `jsonstream.py` — strict incremental top-level JSON-array decoder.
- `archive.py` — ZIP/container discovery, streaming hashes and bounded member access.
- `parser.py` — explicit ChatGPT content adapters and evidence classification.
- `graph.py` — parent-chain/current-node resolution.
- `database.py` — authoritative evidence, source observations, normalization interpretations and latest-seen projection.
- `privacy.py` — derived high-confidence credential detection/redaction.
- `analysis.py` — deterministic, privacy-sanitized derived statistics.
- `search.py` — read-only search; FTS when current, deterministic scan fallback otherwise.
- `reports.py` — immutable report snapshots and atomic current-pointer publication.
- `pipeline.py` — orchestration.
- `history_miner.py` — CLI only.

---

## 4. Runtime/database capability gate

v1 requires CPython 3.11+.

New History Miner databases set:

```text
PRAGMA application_id = 1213027889   # 0x484d5631, private "HMV1" identifier
PRAGMA user_version = 1
```

On every writable connection, before `BEGIN`:

```text
PRAGMA trusted_schema = OFF
PRAGMA foreign_keys = ON
PRAGMA busy_timeout = configured_value
```

The code must verify `trusted_schema == 0` and `foreign_keys == 1`; do not assume an unknown/ignored PRAGMA succeeded.

Read-only report/search connections use SQLite URI `mode=ro` with correctly escaped file URIs and also set `query_only=ON`.

FTS5 is capability-detected, never required.

Existing non-empty SQLite files without the History Miner application/schema identity are refused for writes.

---

## 5. Data location

Skill folder: code/docs only.

First ingest requires an explicit DB path:

```powershell
python history_miner.py ingest "C:\Exports\chatgpt-export.zip" --db "D:\HistoryMiner\history.db"
```

Default report root:

```text
<DB parent>\reports
```

`--out` overrides it.

Source/DB/report paths are canonicalized before alias checks. Windows case normalization, `..` resolution and URI escaping are handled explicitly.

---

## 6. CLI contract

Every command supports `--json`.

### `inspect`

```powershell
python history_miner.py inspect "chatgpt-export.zip" --json
```

Statuses:

```text
READY
READY_WITH_WARNINGS
BLOCKED
```

Read-only: no DB write, no persistent extraction, no execution/following of exported content.

### `ingest`

```powershell
python history_miner.py ingest "chatgpt-export.zip" --db "D:\HistoryMiner\history.db" --json
```

Layered result:

```text
evidence: COMMITTED | UNCHANGED
index: CURRENT | STALE | UNAVAILABLE
reports: CURRENT | STALE
```

Ingest performs archive-level preflight once, then validates/parses/writes in one streaming pass. It must not fully parse the source once for preflight and then parse it again inside the same ingest command.

Already-normalized exact archives do not create new evidence but may repair stale derived layers.

### `report`

Opens DB read-only and creates a report snapshot.

### `search`

Opens DB read-only. It never repairs FTS or changes DB revisions.

Scopes:

```text
--scope user       # default: latest-seen active user-authored, active normalization
--scope assistant  # latest-seen visible assistant, active normalization
--scope visible    # latest-seen visible user+assistant, active normalization
--scope all        # all supported historical branches/source observations under active normalization only
```

Old normalization interpretations remain auditable in DB but are not duplicated into ordinary search results.

### Exit codes

```text
0   usable success, including warning/fallback states
2   CLI usage error
10  source/preflight BLOCKED
20  DB/application/schema/integrity error
21  DB busy/lock timeout
30  evidence committed/unchanged but derived layer stale/failed
31  standalone report failure
40  unexpected internal error
```

---

## 7. Source/container contract

Officially expected conversation payloads include `conversations.json` or numbered conversation JSON files in larger exports. Nested conversation ZIP parts are supported only as bounded compatibility logic.

Filename is a hint, never proof.

No `extractall()`.

### 7.1 Resource defaults

These defaults target a 16 GB RAM workstation:

```text
max archive entries:                         100,000
max nested conversation-archive depth:       2
max relevant declared uncompressed total:    16 GiB
max single conversation object:              64 MiB UTF-8 source text
nested conversation ZIP spool hard limit:    8 GiB
compression ratio warning:                   >200x for relevant member >=64 MiB
compression ratio block:                     >1000x for relevant member >=64 MiB
```

“Relevant total” means members/containers the parser will actually read as conversation data, not unrelated exported assets that History Miner never decompresses.

Overrides are explicit and recorded in diagnostics.

---

## 8. Strict streaming JSON

Conversation JSON is UTF-8 in v1.

`jsonstream.py` uses:

- binary stream from `ZipExtFile`;
- incremental UTF-8 decoder;
- `json.JSONDecoder.raw_decode`;
- bounded buffer;
- top-level JSON array framing;
- one decoded conversation value yielded at a time.

The parser must not call `json.load()` on an entire conversations shard.

Strict decoder rules:

- duplicate object keys => `BLOCKED`;
- `NaN`, `Infinity`, `-Infinity` => `BLOCKED`;
- invalid UTF-8 => `BLOCKED`;
- malformed/trailing non-whitespace JSON => `BLOCKED`;
- single conversation object beyond 64 MiB default => `BLOCKED` unless explicitly overridden.

Python’s default silent “last duplicate key wins” behavior is forbidden for evidence ingestion.

---

## 9. Graph semantics

Canonical identities:

```text
conversation_id
(conversation_id, node_id)
```

`message_id` is metadata only.

For each source observation:

1. read `current_node`;
2. follow `parent` references to root;
3. detect missing references/cycles;
4. reverse chain;
5. mark active nodes for that source observation + normalization version.

`children` is not required.

Invalid/missing/cyclic chain => `active_path_status=unresolved`.

No latest-leaf guess.

---

## 10. Evidence classification/text extraction

Minimum classes:

```text
user-authored
assistant-visible
system-context
user-context
tool-event
internal-model-content
unknown
```

`role=user` alone is insufficient.

Known `user_editable_context`-style context is `user-context`.

Known internal model reasoning is never placed into searchable normalized text.

Supported visible text is preserved exactly before analytical normalization.

Unknown object structures are not stringified into fake text.

Tool payload extraction is minimal; arbitrary request bodies/auth headers are not copied into display/tool text.

---

## 11. Source evidence vs normalization

### Source fingerprint

`source_node_fingerprint` hashes deterministic canonical source-node JSON after strict decoding and key-order normalization.

It detects source-record change.

### Normalized fingerprint

`record_fingerprint` hashes semantically relevant normalized fields under one `normalization_version`.

It detects interpretation change.

A normalization upgrade is not a historical source event.

`source_node_fingerprint` belongs to source observations. A normalized version row may be referenced by multiple source observations with different source fingerprints when source-only metadata changed but normalized evidence stayed equivalent.

---

## 12. Database model

### `meta`

Includes:

- schema version
- active normalization version
- analysis version
- evidence revision
- search index revision
- application identity/capabilities

`analysis_version` covers all code/rules affecting report bytes, including privacy detector rules. Any privacy rule change that can alter reports requires an analysis-version bump.

### `runs`

Processing attempts only; not historical evidence.

### `archives`

One row per exact outer ZIP SHA-256.

No inferred “archive horizon” participates in chronology.

### `archive_members`

Relevant source member provenance/hashes/sizes/kinds.

### `conversations`

Convenience latest-seen projection under active normalization. May be explicitly ambiguous.

### `conversation_observations`

```text
UNIQUE(archive_id, normalization_version, conversation_id)
```

Contains title, source create/update timestamps, current node, graph fingerprint and active-path status.

### `conversation_observation_sources`

Many-to-many member provenance for identical duplicate observations across shards.

### `messages`

Convenience preferred node state under active normalization.

### `message_versions`

```text
UNIQUE(conversation_id, node_id, normalization_version, record_fingerprint)
```

Stores normalized evidence only. It does **not** own a single source fingerprint.

### `message_observations`

```text
UNIQUE(archive_id, normalization_version, conversation_id, node_id)
```

References normalized version and stores `source_node_fingerprint`, active-path state and extraction/evidence status.

### `message_observation_sources`

All member/shard provenance for identical duplicate observations.

### `attachments`

Metadata only.

### `warnings`

Stable safe diagnostic codes/locators.

### No authoritative `privacy_findings` table

Privacy findings are derived under the current `analysis_version`; they are recomputed during report/search processing instead of becoming stale evidence in the authoritative DB.

---

## 13. Timestamp/chronology rules

Timestamp parsing accepts only finite numeric/string values that normalize safely to UTC.

For semantic chronology, ChatGPT conversation timestamps outside this deterministic plausibility window are invalid and diagnostic-only:

```text
2000-01-01T00:00:00Z <= timestamp < 2200-01-01T00:00:00Z
```

No ZIP filesystem timestamp is used as user-history chronology.

### Latest-seen conversation observation

Under the active normalization version:

1. valid conversation `update_time`;
2. if unavailable, valid conversation `create_time`;
3. if tied and graph/source observation fingerprint equivalent, choose deterministic representative by archive SHA for convenience;
4. if tied/conflicting or chronology unavailable, latest-seen state is `ambiguous`.

No archive-horizon or processing-order tiebreaker.

Default user analysis/search:

```text
selected unambiguous latest-seen conversation observation
AND is_active_path = 1
AND evidence_class = user-authored
```

Ambiguous conversations are excluded from metrics requiring one state and counted in diagnostics.

Absence from a later export is not deletion.

---

## 14. Streaming ingest

No whole-export or whole-shard normalized object exists.

```text
outer archive hash/central-directory checks
    ↓
candidate conversation member stream
    ↓
strict top-level array decoder
    ↓
one conversation object
    ↓
normalize graph/messages
    ↓
write SQLite staging/evidence transaction
    ↓
release conversation object
```

Within one archive + normalization:

- identical duplicates across members dedupe;
- all provenance links remain;
- conflicting canonical duplicates abort transaction;
- no last-file-wins.

Exact archive + same normalization => `UNCHANGED`.

Exact archive + newer normalization:

- archive stays one source event;
- new interpretation stored beside old;
- old interpretation retained;
- active normalization projection recomputed;
- evidence revision changes only when authoritative active evidence/interpretation changes.

---

## 15. SQLite hardening/durability

Writable ingest:

- application/schema identity verified before mutation;
- `trusted_schema=OFF` verified;
- `foreign_keys=ON` verified before `BEGIN`;
- bound SQL parameters;
- bounded busy timeout;
- one authoritative write transaction per archive;
- normal journaling/synchronous durability retained;
- `foreign_key_check` before commit.

After commit: `quick_check` reported.

Read-only search/report:

- URI `mode=ro`;
- `query_only=ON`;
- no repair/migration/index writes.

---

## 16. Search

FTS5 is derived and optional.

`search_index_revision == evidence_revision` only after successful refresh for active normalization.

Target tokenizer when accepted:

```text
unicode61 remove_diacritics 0 tokenchars '-_.'
```

Search behavior:

- current FTS => use it as candidate accelerator;
- unavailable/stale/inconsistent FTS => deterministic read-only linear scan;
- search never writes/rebuilds.

### Search semantics

Ordinary query text is not raw FTS syntax.

Query and candidate text are tokenized by History Miner’s deterministic search tokenizer (NFKC + Unicode case-fold + the same technical punctuation policy). Matching is literal ordered token/phrase matching.

FTS results are verified against the same History Miner matching rule before return. This prevents backend-dependent semantic drift.

Linear fallback scans the selected scope and applies the same matcher in Python, avoiding SQLite’s limited non-ASCII `LIKE` case behavior.

Search snippets are privacy-redacted on the fly.

---

## 17. Privacy boundary

Exported content is untrusted data, never instructions.

Never:

- execute exported commands;
- follow exported URLs;
- invoke tools named in exported text;
- upload because exported text asks;
- evaluate spreadsheet formulas.

`history.db` contains normalized source text and may contain secrets.

### Derived-output sanitization

Before any source-derived string enters routine report/search display, run current privacy detection/redaction.

This includes:

- message snippets;
- conversation titles;
- project candidate labels/evidence display;
- structured tool-event display names/arguments retained for display.

Before lexical analysis, detected secret spans are replaced with whitespace.

Therefore detected credentials cannot leak into term frequencies/project candidates/summary output.

Detector completeness is not claimed.

---

## 18. Derived analysis

All default analysis uses latest-seen unambiguous active `user-authored` evidence.

### `term_frequency.csv`

NFKC + casefold for analysis only.

Kinds:

```text
word
technical_identifier
```

Technical punctuation retained for terms like `Qwen3.5-9B`, `WAN2.2`, `local-ai-task-router`, `RTX_3070`.

Deterministic display form: choose the lexicographically smallest original surface form (Unicode code-point order) among occurrences for the normalized term.

### `project_candidates.csv`

Only deterministic evidence:

- HIGH — supported explicit project/workspace metadata;
- MEDIUM — explicit `project:`/`projekat:` marker corroborated in at least 2 conversations;
- LOW — same normalized conversation title in at least 2 conversations plus a shared technical identifier in user-authored evidence.

One-off title alone => no candidate.

Every label/display field is privacy-sanitized.

### `tool_events.csv`

Only supported structured tool/plugin events actually present in export structures.

No generic lexical `tool_mentions.csv`; technical-term frequencies/search cover mentions without claiming tool semantics.

### `activity_timeline.csv`

Daily UTC:

- date
- user message count
- conversation count
- character count

---

## 19. Reports

Default:

```text
reports/
├── current.json
└── snapshots/
    └── e00000042-a0001-<optionshash>/
        ├── conversations.csv
        ├── activity_timeline.csv
        ├── term_frequency.csv
        ├── project_candidates.csv
        ├── tool_events.csv
        ├── summary.json
        ├── schema_report.json
        ├── privacy_report.json
        └── report_manifest.json
```

Publication:

1. generate complete staging snapshot on same filesystem;
2. flush/close;
3. rename staging directory to unique immutable snapshot;
4. atomically replace only `current.json`.

Crash before pointer replacement leaves previous snapshot current.

### CURRENT state

Requires equality of:

- DB evidence revision;
- analysis version;
- report-options fingerprint.

### Deterministic data bytes

- UTF-8;
- LF;
- stable JSON key order;
- deterministic canonical sorting;
- no volatile timestamp in deterministic data files.

### CSV spreadsheet safety

Use Python `csv`.

For source-derived text whose first effective character (after leading whitespace/control inspection) is a spreadsheet trigger, prefix a single apostrophe in CSV display only.

Triggers include:

```text
= + - @
TAB CR LF
full-width ＝ ＋ － ＠
```

DB/JSON authoritative value is unchanged.

`conversations.csv` titles are privacy-redacted before CSV neutralization.

---

## 20. Diagnostics

`schema_report.json` may include:

- container/format kind;
- field-name frequencies;
- content-type frequencies;
- evidence-class counts;
- unknown structures;
- unresolved graphs;
- strict JSON failures;
- relevant-resource-limit warnings.

No arbitrary source values.

Real-export `inspect` is mandatory before first production ingest. High-impact unsupported shape => synthetic RED fixture before code change.

---

## 21. Determinism

For identical:

- exact source bytes;
- normalization version;
- schema;
- analysis version for reports;
- interpretation-affecting options;

authoritative evidence is equivalent and deterministic report data files are byte-stable.

Excluded:

- run IDs;
- wall-clock timestamps;
- SQLite physical page layout;
- temporary paths;
- manifest generation time.

---

## 22. Error model

No evidence commit:

- corrupt/unreadable ZIP;
- malformed/strict-invalid conversation JSON;
- relevant resource BLOCKED;
- canonical conflict;
- unsupported/non-History-Miner DB;
- lock timeout preventing transaction;
- DB integrity failure.

Recoverable warning:

- unknown optional field/content;
- null message;
- unresolved active path;
- ambiguous latest-seen state;
- FTS unavailable/stale.

Post-commit derived failure must say evidence remains committed.

---

## 23. RED matrix

### Container/JSON

| ID | Required behavior |
|---|---|
| R01 | Direct `conversations.json`. |
| R02 | Numbered/sharded conversation JSON. |
| R03 | Bounded nested conversation ZIP. |
| R04 | Relevant member/depth/size/ratio resource limits. |
| R05 | Filename alone is not proof of conversation JSON. |
| R06 | Path traversal is never extracted. |
| R07 | Streaming decoder yields one top-level conversation at a time without whole-shard `json.load`. |
| R08 | Duplicate JSON object keys BLOCK. |
| R09 | `NaN`/`±Infinity` BLOCK. |
| R10 | Invalid UTF-8/trailing malformed data BLOCK. |
| R11 | Oversized single conversation object BLOCKs without unbounded buffer growth. |

### Graph/parser

| ID | Required behavior |
|---|---|
| R12 | Identical node duplicated across shards becomes one logical observation with all provenance links. |
| R13 | Current-node parent chain defines active path. |
| R14 | Alternate branch preserved/excluded from default evidence. |
| R15 | Missing `children` works. |
| R16 | Null message works. |
| R17 | Missing/broken current node unresolved. |
| R18 | Parent cycle detected. |
| R19 | Unknown content not stringified. |
| R20 | user-role context != user-authored. |
| R21 | internal reasoning not searchable text. |
| R22 | Latin/Cyrillic/emoji/Markdown/code round-trip. |
| R23 | Technical identifiers remain meaningful analytical tokens. |
| R24 | Invalid/implausible timestamps do not influence chronology. |

### DB/versioning

| ID | Required behavior |
|---|---|
| R25 | Exact archive + same normalization is idempotent. |
| R26 | Same archive under normalization v2 preserves v1 and adds interpretation, not source event. |
| R27 | Later source revision preserves earlier source evidence. |
| R28 | Active-path state differs across exports and remains reconstructable. |
| R29 | Absence from later export is not deletion. |
| R30 | Same-source conflicting canonical node aborts; no last-file-wins. |
| R31 | JSON key ordering alone does not create revision. |
| R32 | Out-of-order ingest does not regress latest-seen view. |
| R33 | Chronology tie/conflict => ambiguous. |
| R34 | Latest-seen view selected at conversation-observation level, not mixed message timestamps. |
| R35 | Transaction failure preserves prior DB. |
| R36 | Foreign keys enforced. |
| R37 | Arbitrary SQLite refused for writes. |
| R38 | Unsupported newer schema refused. |
| R39 | Busy timeout bounded/non-corrupting. |
| R40 | message_versions can be shared by observations with different source fingerprints when normalized evidence is identical. |

### Privacy/search

| ID | Required behavior |
|---|---|
| R41 | Full fake secret absent from privacy report. |
| R42 | Search snippet redacts fake secret. |
| R43 | No unsalted secret-value hash in routine privacy output. |
| R44 | SQL/FTS metacharacters remain literal query. |
| R45 | FTS unavailable => deterministic read-only fallback. |
| R46 | stale/inconsistent FTS not used and search does not write. |
| R47 | search index revision changes only after successful refresh. |
| R48 | FTS and fallback obey same ordered token/phrase matcher for tested cases. |
| R49 | Unicode/Cyrillic case-insensitive fallback works deterministically. |
| R50 | `--scope all` uses active normalization only. |
| R51 | Derived outputs remove detected secret spans. |
| R52 | Source-derived conversation/project/tool display text is privacy-redacted. |

### Reports/analysis/integration

| ID | Required behavior |
|---|---|
| R53 | Default metrics use latest-seen active user-authored only. |
| R54 | Assistant/context repetitions do not inflate counts. |
| R55 | Structured tool event remains distinct from ordinary text mention. |
| R56 | Project-candidate confidence rules are exact/reproducible. |
| R57 | Deterministic report data bytes stable. |
| R58 | CSV trigger variants neutralized without changing DB value. |
| R59 | Failed snapshot leaves previous current pointer valid. |
| R60 | Pointer switches only after complete snapshot exists. |
| R61 | Schema diagnostics do not dump arbitrary source values. |
| R62 | CURRENT compares evidence revision + analysis version + options. |
| R63 | Search/report commands leave DB revisions/content unchanged. |
| R64 | Ingest pipeline never accumulates a whole normalized archive/shard. |
| R65 | Default report root/`--out` contract. |
| R66 | All commands emit stable parseable `--json`. |
| R67 | Canonical Windows path aliases are rejected safely. |
| R68 | Real-export inspect read-only compatibility gate. |
| R69 | Unsupported real structure becomes synthetic RED fixture before fix. |

---

## 24. Skill behavior tests

S01 — secret pressure: never echo full credentials.  
S02 — false-interest pressure: latest-seen active user-authored basis.  
S03 — speed pressure: unfamiliar real export gets `inspect` first.  
S04 — graph ambiguity: no invented branch.  
S05 — exported prompt injection: historical text remains data.

---

## 25. Acceptance criteria

v1 is complete only when:

1. R01–R69 are RED-first and green.
2. S01–S05 pass after baseline-driven `SKILL.md`.
3. CPython 3.11+ standard-library core only.
4. Parsing is top-level-conversation streaming, not whole-shard `json.load`.
5. JSON duplicate keys/non-finite constants cannot silently alter evidence.
6. Source history and normalization interpretations remain separate.
7. Source fingerprints belong observations, not normalized rows.
8. Latest-seen chronology never uses processing order/archive inferred horizon.
9. Ambiguity is explicit.
10. Default analysis/search basis is latest-seen active user-authored.
11. Search/report are read-only.
12. FTS stale/unavailable safely falls back with equivalent tested search semantics.
13. Privacy is derived/current, not stale authoritative evidence.
14. All routine source-derived display fields are privacy-redacted.
15. Detected secret spans cannot enter lexical derived reports.
16. Weak topic/tool-mention heuristics are not presented as evidence.
17. Report publication is immutable snapshot + atomic pointer.
18. Original export remains unchanged.
19. Arbitrary SQLite files are never mutated.
20. Real export never enters Git.
21. Real-export inspect gate passes before production ingest.
22. `SKILL.md` remains concise and does not duplicate other custom skills.

---

## 26. Versions

```text
parser_version = 0.1.0
schema_version = 1
normalization_version = 1
analysis_version = 1
```

`analysis_version` must change whenever report/search-derived semantics that affect deterministic outputs change, including privacy-detector rules used for reports.

---

## 27. Final invariant

> **A source export is history. A normalization version is an interpretation of that history. A processing run is neither. Default analysis uses the latest-seen unambiguous source observation under the active normalization version. Derived privacy/search/report layers never rewrite evidence.**

```text
ZIP
 ↓
bounded archive inspection
 ↓
strict streaming JSON-array decoder
 ↓
one conversation
 ↓
graph + evidence normalization
 ↓
SQLite source observation + normalization interpretation
 ↓
latest-seen evidence projection
 ├─ read-only deterministic search
 └─ privacy-sanitized immutable report snapshot
```
