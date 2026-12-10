# History Miner v1 — Data Schema Contract

Version identifiers:

```text
schema_version: 1
normalization_version: 1
analysis_version: 1
application_id: 1213027889
```

## Evidence model

A **source observation** records what one exact source export showed. A **normalization interpretation** records how one normalization version interpreted that source evidence. Processing runs are operational history only and are never treated as user-history events.

The outer archive is keyed by exact SHA-256. Conversation observations are keyed by archive, normalization version and conversation ID. Message observations preserve source-node fingerprint, branch membership and provenance; normalized message versions are keyed by their record fingerprint and may be referenced by multiple source observations.

`source_node_fingerprint` belongs to the observation. `record_fingerprint` belongs to the normalized interpretation. A parser/normalization upgrade must therefore not fabricate a new source event.

## Latest-seen projection

The default analysis/search view is the **latest-seen** unambiguous conversation observation under the active normalization version. Source chronology uses valid conversation `update_time`, then valid conversation `create_time`. Processing order is not chronology, and **archive horizon is not used** as a tiebreaker. Tied conflicting observations remain ambiguous.

The `conversations` and `messages` tables are convenience projections. Observation/version tables remain authoritative evidence. Absence from a later export is not deletion.

## Main tables

- `meta` — schema/normalization/analysis/evidence/search revisions.
- `runs` — processing attempts, not history observations.
- `archives`, `archive_members` — exact source provenance.
- `conversation_observations`, `conversation_observation_sources` — per-export conversation evidence and shard provenance.
- `conversation_active_paths` — active node order for resolved observations ingested with v0.2.0 or newer, including nodes without message records.
- `message_versions` — normalized message interpretations.
- `message_observations`, `message_observation_sources` — per-export node evidence and shard provenance.
- `conversations`, `messages` — latest-seen convenience projection.
- `attachments` — metadata only.
- `warnings` — stable safe diagnostics.

There is no authoritative privacy-findings table; privacy findings are derived under the current analysis rules.

## Derived layers

FTS is derived and revision-tracked. It is current only when `search_index_revision == evidence_revision`.

Reports are published as an **immutable snapshot** under `reports/snapshots/`. A complete snapshot is generated first; only then is `current.json` atomically replaced to point at it. Report CURRENT state requires matching evidence revision, analysis version and report-options fingerprint.
