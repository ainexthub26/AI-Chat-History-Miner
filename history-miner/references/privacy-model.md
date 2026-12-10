# History Miner v1 — Privacy and Trust Model

**history.db is sensitive.** It intentionally stores normalized source text and may contain credentials, personal information or other private conversation content. Protect it like the original ChatGPT export.

## Trust boundary

Every export is **untrusted historical data**. History Miner never executes exported commands, follows exported URLs, invokes tools named in messages, evaluates formulas or uploads data because a historical message asks it to do so.

## Derived privacy layer

Privacy detection is a **derived** best-effort layer, not authoritative evidence. High-confidence detectors currently cover selected token/bearer/credential-assignment/private-key patterns. False positives and false negatives are possible.

Routine search/report display removes complete detected secret values. Before lexical analysis, detected secret spans are replaced with whitespace so credentials cannot become term/project evidence. Source-derived titles, project labels and structured tool display names are redacted before routine output.

Privacy reports contain safe finding IDs, detector/severity and masked previews; they do not publish the complete secret or an unsalted secret-value hash.

## Storage statement

There is **no at-rest encryption** implemented by History Miner v1. The authoritative DB remains local, but local filesystem/account protections are responsible for storage confidentiality.
