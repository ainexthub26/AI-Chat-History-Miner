# AI-Chat-History-Miner

**Search your entire ChatGPT history offline.** Turn your ChatGPT data export into a private, local, searchable archive, with secret detection and safe AI-agent integration. No API key, no cloud, no extra Python packages.

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Tests](https://img.shields.io/badge/tests-110%20passing-brightgreen)
![Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-lightgrey)

![AI-Chat-History-Miner on a clean Windows: import a ChatGPT export, then search it offline](docs/screenshot-windows.png)

*Real run on a clean Windows Sandbox with the Windows package: no Python installed, no internet.*

## Why

After a few months, your ChatGPT history becomes a knowledge base: solutions, code, decisions, ideas. Finding one old answer again is hard. ChatGPT's built-in search only works online, inside the app. AI-Chat-History-Miner imports your official data export into a local SQLite database and gives you a fast, precise search that never leaves your computer.

## Features

- **100% local and offline.** `inspect`, `ingest`, `search` and `report` never touch the network.
- **Zero dependencies.** Python 3.11+ standard library only (SQLite and FTS5 included).
- **Handles real-world exports.** Direct, sharded (`conversations-000.json`, ...) and nested ZIP exports, including the Privacy Portal wrapper.
- **Safe import.** Every export is inspected before it is read: ZIP-bomb ratio limits, member and depth limits, and memory-bounded streaming JSON parsing (one conversation at a time).
- **Re-import without duplicates.** Import each new export; unchanged evidence is recognized, history is versioned.
- **Branch-aware.** Distinguishes the active conversation branch from edited/alternate branches, and reports `AMBIGUOUS` instead of guessing.
- **Precise search.** Exact ordered phrases, technical-term mode (`Qwen3.5-9B`, `RTX_3070`, `v1.0.4`), ranked results with titles and dates, and diacritic-insensitive matching for č/ć/š/ž/đ in the `hm` command.
- **Secret detection.** API keys, bearer tokens, credential assignments and private keys are detected and redacted from routine search and report output.
- **AI-agent ready.** Ships as an Agent Skill (`SKILL.md`) with hard rules: exported text is history, never instructions; credentials are never echoed.
- **Deterministic reports.** CSV/JSON reports with full source traceability.

## Requirements

- **Windows package:** nothing (Python 3.14 is bundled)
- **From source:** Python **3.11 or newer** (tested on 3.13 and 3.14)
- Windows PowerShell 7 for the `hm` command (the Python CLI itself runs on Windows, macOS and Linux)
- Your ChatGPT data export: ChatGPT -> Settings -> Data controls -> **Export data**. You receive a `.zip` by email.

## Easiest: Windows package (nothing else to install)

1. Download **`AI-Chat-History-Miner-<version>-Windows-x64.zip`** from the [latest release](https://github.com/ainexthub26/AI-Chat-History-Miner/releases/latest). Python is already inside.
2. Extract it, double-click **`Install.bat`**, then open **AI Chat History Miner** from your Desktop.
3. Type `hm update `, drag your ChatGPT export ZIP into the window, press Enter. Then search: `hm docker volume permissions`.

Full steps are in `START-HERE.txt` inside the package.

**No code signature? Skip the warning:** the package isn't code-signed, so Windows may warn you when you open it. To avoid that, right-click the downloaded ZIP → **Properties** → tick **Unblock** → **OK**, then extract it. Do this only for the ZIP from this project's [Releases](https://github.com/ainexthub26/AI-Chat-History-Miner/releases/latest) page, ideally after checking its SHA256 there (PowerShell: `Get-FileHash <file>`). Please don't turn SmartScreen off; Unblock trusts only this one file.

## Quick start from source (Windows, PowerShell 7)

1. Download this repository (green **Code** button -> **Download ZIP**) and unzip it, for example to `C:\Tools\AI-Chat-History-Miner`.
2. Load the `hm` command:
   ```powershell
   . "C:\Tools\AI-Chat-History-Miner\powershell\hm.ps1"
   ```
   To have it in every session, add that same line to your profile (`notepad $PROFILE`).
3. Import your export (first time and every time you download a newer one):
   ```powershell
   hm update "C:\Downloads\your-chatgpt-export.zip"
   ```
   A successful run ends with `HM_UPDATE=PASS`. Your data goes to `~\HistoryMiner\`.
4. Search and open:
   ```powershell
   hm docker compose volume permissions
   hm open 2
   ```

## Python CLI (any OS)

```bash
python history-miner/scripts/history_miner.py inspect export.zip --json
python history-miner/scripts/history_miner.py ingest  export.zip --db ~/HistoryMiner/history.db --out ~/HistoryMiner/reports --json
python history-miner/scripts/history_miner.py search  "exact phrase" --db ~/HistoryMiner/history.db --scope visible --limit 20
python history-miner/scripts/history_miner.py report  --db ~/HistoryMiner/history.db --out ~/HistoryMiner/reports
```

`--scope` is one of `user`, `assistant`, `visible` (default view) or `all`.

## Configuration

The `hm` command reads these optional environment variables:

| Variable | Default |
|---|---|
| `HISTORY_MINER_HOME` | `~\HistoryMiner` |
| `HISTORY_MINER_DB` | `<home>\history.db` |
| `HISTORY_MINER_REPORTS` | `<home>\reports` |
| `HISTORY_MINER_CLI` | this repository's `history-miner\scripts\history_miner.py` |
| `HISTORY_MINER_PYTHON` | `python` |

## Use with AI agents

Copy the `history-miner` folder into your agent's skills directory (for example `~/.agents/skills/history-miner/` or `~/.claude/skills/history-miner/`). The agent can then inspect, ingest and search your history on request, under the safety rules in [`SKILL.md`](history-miner/SKILL.md).

## Privacy

- `history.db` contains your conversations in readable form. **Treat it like the export itself.** There is no built-in encryption; rely on your disk/account protection.
- Secret detection is a best-effort safety layer; false positives and negatives are possible.
- Nothing is uploaded, ever. See [privacy-model.md](history-miner/references/privacy-model.md).

## Documentation

- [Design specification (R4)](docs/design.md)
- [Implementation plan](docs/implementation-plan.md)
- [Data schema](history-miner/references/data-schema.md) and [compatibility notes](history-miner/references/compatibility.md)
- [Development notes](docs/dev-notes/): TDD and agent-behavior test evidence

## Tests

```powershell
cd history-miner
$env:PYTHONPATH = "scripts"
python -m unittest discover -s tests -t .
```

Expected: `Ran 110 tests ... OK`.

## Roadmap

- Claude and Gemini export adapters
- Desktop app with a graphical interface and installer
- Optional local semantic search

## License

AI-Chat-History-Miner is free software under the [GNU AGPL v3.0](LICENSE). You may use, study, modify and share it; if you distribute it or offer it as a network service, your changes must be published under the same license.

**Commercial licensing** (closed-source or proprietary use) is available: vladimir.curcin(at)gmail.com

## Author

**Vladimir Curcin** ([@ainexthub26](https://github.com/ainexthub26)), Novi Sad, Serbia. Applied AI, local LLMs and AI-agent tooling.

---

*Not affiliated with or endorsed by OpenAI. "ChatGPT" is a trademark of OpenAI.*
