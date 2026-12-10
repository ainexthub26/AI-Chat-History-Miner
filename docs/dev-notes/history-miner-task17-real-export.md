# History Miner v1 — Task 17 real-export compatibility evidence

Date: 2026-10-04

- The user's real export remained external to Git and was inspected read-only.
- The first real `inspect --json` run returned `BLOCKED / NO_CONVERSATION_JSON`.
- Central-directory inspection showed a Privacy Portal outer wrapper named like `User Online Activity/Conversations__<64-hex>-chatgpt-0001.zip`.
- That wrapper contained numbered `conversations-000.json` / `conversations-001.json` shards.
- A synthetic RED fixture was added as `test_reads_privacy_portal_chatgpt_nested_bundle`; it failed because the wrapper was not recognized.
- The nested-bundle recognizer was minimally extended to the exact 64-hex Privacy Portal pattern; existing unrelated-ZIP false-positive tests remained green.
- Full suite after the fix: 105/105 PASS with `ResourceWarning` treated as error.
- Re-running read-only `inspect --json` against the same real export returned `READY`, 120 conversations, 2 conversation members, 0 warnings.
- No production ingest was run.
