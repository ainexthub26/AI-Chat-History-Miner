# History Miner v1 — Compatibility Contract

## Commands

The stable v1 commands are:

- `inspect` — read-only export compatibility inspection.
- `ingest` — stream evidence into an explicit History Miner DB path, then refresh derived layers.
- `report` — read the DB read-only and publish an immutable report snapshot.
- `search` — read the DB read-only and search with FTS when current or deterministic fallback otherwise.

All four commands support `--json`.

## Supported export containers

The primary supported ChatGPT export form contains `conversations.json`. Larger exports may use **numbered** conversation JSON shards such as `conversations-001.json`.

History Miner also has bounded **nested** conversation-ZIP **compatibility** support for explicitly recognized conversation-part bundle names. Confirmed compatibility forms include the Privacy Portal wrapper pattern `User Online Activity/Conversations__<64-hex>-chatgpt-<number>.zip`, inside which numbered `conversations-*.json` shards may appear. This is defensive compatibility logic, not a claim that one nested layout is a permanent OpenAI contract. Unrelated ZIP assets are not recursively interpreted as conversation bundles.

Filename alone is never proof of conversation data; records must validate structurally.

## Strict JSON behavior

Conversation shards must be UTF-8 top-level JSON arrays and are decoded incrementally one conversation value at a time. History Miner rejects:

- duplicate JSON object keys;
- `NaN`;
- `Infinity` and `-Infinity`;
- invalid UTF-8;
- non-JSON Unicode whitespace;
- malformed/trailing data;
- a single conversation above the configured value-size limit.

The importer does not use whole-shard `json.load()` and does not use unrestricted ZIP extraction.

## Resource and archive safety

The v1 defaults bound archive entry count, recognized nested depth, relevant declared uncompressed conversation data, single-conversation size, nested spool size and suspicious compression ratios. Non-conversation assets are not charged against the relevant conversation-data budget because History Miner does not decompress them.

Source/member paths are provenance only. No archive member is broadly extracted to the filesystem.

## Real export gate

Synthetic fixtures establish deterministic behavior, but they cannot prove every future ChatGPT export shape. The formal **real-export inspect gate** remains mandatory before first production ingest. `inspect` must be run read-only against the user's actual unmodified export. A high-impact unsupported structure is first reduced to a synthetic RED fixture before parser support changes.
