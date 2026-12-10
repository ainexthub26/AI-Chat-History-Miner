# AI-Chat-History-Miner - "hm" PowerShell command
# Copyright (C) 2026 Vladimir Curcin
# Licensed under the GNU Affero General Public License v3.0 (see LICENSE).
#
# Load it once per session, or add this line to your PowerShell profile:
#   . "<path-to-repo>\powershell\hm.ps1"
#
# Usage:
#   hm update <ChatGPT-export.zip>   import or refresh your ChatGPT export
#   hm <search terms>                search your history (top 10 results)
#   hm open <n>                      open result n in the browser
#
# Optional settings (environment variables):
#   HISTORY_MINER_HOME    data folder        (default: ~\HistoryMiner)
#   HISTORY_MINER_DB      SQLite database    (default: <home>\history.db)
#   HISTORY_MINER_REPORTS reports folder     (default: <home>\reports)
#   HISTORY_MINER_CLI     history_miner.py   (default: this repo's copy)
#   HISTORY_MINER_PYTHON  Python executable  (default: bundled python\python.exe, else python)

$global:HM_HOME = if ($env:HISTORY_MINER_HOME) { $env:HISTORY_MINER_HOME } else { Join-Path $HOME 'HistoryMiner' }
$global:HM_DB = if ($env:HISTORY_MINER_DB) { $env:HISTORY_MINER_DB } else { Join-Path $global:HM_HOME 'history.db' }
$global:HM_REPORTS = if ($env:HISTORY_MINER_REPORTS) { $env:HISTORY_MINER_REPORTS } else { Join-Path $global:HM_HOME 'reports' }
$global:HM_CLI = if ($env:HISTORY_MINER_CLI) { $env:HISTORY_MINER_CLI } else { Join-Path (Split-Path -Parent $PSScriptRoot) 'history-miner\scripts\history_miner.py' }
$global:HM_PYTHON = if ($env:HISTORY_MINER_PYTHON) { $env:HISTORY_MINER_PYTHON } else { $hmBundled = Join-Path (Split-Path -Parent $PSScriptRoot) 'python\python.exe'; if (Test-Path -LiteralPath $hmBundled) { $hmBundled } else { 'python' } }

function hm {

    # HM_SEARCH_V2_NATURAL_RANKED

    param(
        [Parameter(ValueFromRemainingArguments=$true)]
        [string[]]$Query
    )
    # HM_SUBCOMMAND_UPDATE_V1_DIRECT
    # Canonical syntax: hm update <export.zip>
    if (
        $Query.Count -ge 1 -and
        [string]$Query[0] -ieq "update"
    ) {
        if ($Query.Count -lt 2) {
            Write-Host "HM_UPDATE=FAIL"
            Write-Host "Usage: hm update <export.zip>"
            return
        }

        $updateArgs = @($Query | Select-Object -Skip 1)

        # Validated hm-update logic, kept as a local scriptblock.
        $updateRunner = {
    param(
        [Parameter(Position=0, Mandatory=$true)]
        [string]$Export
    )

    $cli     = $global:HM_CLI
    $db      = $global:HM_DB
    $reports = $global:HM_REPORTS

    if (-not (Test-Path -LiteralPath $Export -PathType Leaf)) {
        Write-Host "HM_UPDATE=FAIL"
        Write-Host "Export not found: $Export"
        return
    }

    if (-not (Test-Path -LiteralPath $cli -PathType Leaf)) {
        Write-Host "HM_UPDATE=FAIL"
        Write-Host "History Miner CLI not found: $cli (set HISTORY_MINER_CLI)"
        return
    }

    if (-not (Test-Path -LiteralPath $db -PathType Leaf)) {
        # First import: the History Miner CLI creates a new database.
        Write-Host "No database yet, creating a new one: $db"
        $dbDir = Split-Path -Parent $db
        if ($dbDir) { New-Item -ItemType Directory -Force -Path $dbDir | Out-Null }
    }

    $resolved = (Resolve-Path -LiteralPath $Export).Path

    Write-Host "INSPECT..."

    $inspectRaw = @(
        & $global:HM_PYTHON -B $cli inspect $resolved --json 2>&1
    )

    if ($LASTEXITCODE -ne 0) {
        Write-Host "HM_UPDATE=FAIL"
        Write-Host ($inspectRaw -join "`n")
        return
    }

    try {
        $inspect = ($inspectRaw -join "`n") | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        Write-Host "HM_UPDATE=FAIL"
        Write-Host "Inspect output is not valid JSON."
        Write-Host ($inspectRaw -join "`n")
        return
    }

    $warningCount = @($inspect.warnings).Count

    Write-Host "INSPECT=$($inspect.status) conversations=$($inspect.conversation_count) warnings=$warningCount"

    if ($inspect.status -notin @("READY", "READY_WITH_WARNINGS")) {
        Write-Host "HM_UPDATE=FAIL"
        Write-Host "Export was not approved for ingest."
        return
    }

    Write-Host "INGEST..."

    $ingestRaw = @(
        & $global:HM_PYTHON -B $cli ingest `
            $resolved `
            --db $db `
            --out $reports `
            --json 2>&1
    )

    $ingestExit = $LASTEXITCODE

    try {
        $ingest = ($ingestRaw -join "`n") | ConvertFrom-Json -ErrorAction Stop
    }
    catch {
        Write-Host "HM_UPDATE=FAIL"
        Write-Host "Ingest output is not valid JSON."
        Write-Host ($ingestRaw -join "`n")
        return
    }

    Write-Host "EVIDENCE=$($ingest.evidence)"
    Write-Host "INDEX=$($ingest.index)"
    Write-Host "REPORTS=$($ingest.reports)"
    Write-Host "REVISION=$($ingest.evidence_revision)"
    Write-Host "WARNINGS=$(@($ingest.warnings).Count)"

    if (
        $ingestExit -eq 0 -and
        $ingest.evidence -in @("COMMITTED", "UNCHANGED") -and
        $ingest.reports -eq "CURRENT" -and
        $ingest.index -in @("CURRENT", "UNAVAILABLE")
    ) {
        Write-Host "HM_UPDATE=PASS"
        return
    }

    Write-Host "HM_UPDATE=FAIL"
}
        & $updateRunner @updateArgs
        return
    }

    if (-not $Query) {
        Write-Host "Usage: hm <search terms>   |   hm open <n>   |   hm update <export.zip>"
        return
    }

    $cli     = $global:HM_CLI
    $db      = $global:HM_DB
    $reports = $global:HM_REPORTS
    # HM_SUBCOMMAND_OPEN_V2_DIRECT
    # Enables: hm open 1
    if (
        $Query.Count -ge 1 -and
        [string]$Query[0] -ieq "open"
    ) {
        $openIndex = 1

        if ($Query.Count -ge 2) {
            $parsedIndex = 0

            if (-not [int]::TryParse(
                [string]$Query[1],
                [ref]$parsedIndex
            )) {
                Write-Host "HM_OPEN=FAIL"
                Write-Host "Usage: hm open 1"
                return
            }

            $openIndex = $parsedIndex
        }

        if ($openIndex -lt 1 -or $openIndex -gt 10) {
            Write-Host "HM_OPEN=FAIL"
            Write-Host "Result number must be 1-10."
            return
        }

        $rows = @($global:HM_LAST_RESULTS)

        if ($rows.Count -eq 0) {
            Write-Host "No remembered hm results in this session."
            Write-Host "Run a search first, for example: hm sqlite fts5 ranking"
            return
        }

        if ($openIndex -gt $rows.Count) {
            Write-Host "HM_OPEN=FAIL"
            Write-Host "Requested result: $openIndex"
            Write-Host "Available results: 1-$($rows.Count)"
            return
        }

        $row = $rows[$openIndex - 1]

        $cid   = [string]$row.conversation_id
        $title = [string]$row.title

        if ([string]::IsNullOrWhiteSpace($cid)) {
            Write-Host "HM_OPEN=FAIL"
            Write-Host "Result has no conversation_id."
            return
        }

        if ([string]::IsNullOrWhiteSpace($title)) {
            $title = "(untitled)"
        }

        $url = "https://chatgpt.com/c/$cid"

        Write-Host "Opening [$openIndex] $title"
        Write-Host "conversation_id=$cid"
        Write-Host "URL=$url"

        try {
            Start-Process $url
            Write-Host "HM_OPEN=PASS"
        }
        catch {
            Write-Host "HM_OPEN=FAIL"
            Write-Host $_.Exception.Message
        }
        return
    }

    $text    = ($Query -join " ").Trim()

    # HM_OPEN_V1_RESULT_CACHE
    # Cache holds only the last hm search in this PowerShell session.
    $global:HM_LAST_RESULTS = @()

    # HM_SEARCH_V2_3_CONVERSATION_METADATA
    # Metadata is best-effort and never affects search/ranking.
    $conversationMeta = @{}

    try {
        $currentPath = Join-Path $reports "CURRENT.json"

        if (Test-Path -LiteralPath $currentPath -PathType Leaf) {
            $current = Get-Content -LiteralPath $currentPath -Raw |
                ConvertFrom-Json -ErrorAction Stop

            $snapshot = [string]$current.snapshot

            if (-not [string]::IsNullOrWhiteSpace($snapshot)) {
                $snapshotPath = Join-Path $reports $snapshot

                if (-not (Test-Path -LiteralPath $snapshotPath -PathType Container)) {
                    $snapshotPath = Join-Path (Join-Path $reports "snapshots") $snapshot
                }

                $conversationCsv = Join-Path $snapshotPath "conversations.csv"

                if (Test-Path -LiteralPath $conversationCsv -PathType Leaf) {
                    foreach ($row in @(Import-Csv -LiteralPath $conversationCsv)) {
                        $cid = [string]$row.conversation_id

                        if (-not [string]::IsNullOrWhiteSpace($cid)) {
                            $conversationMeta[$cid] = [pscustomobject]@{
                                title           = [string]$row.title
                                create_time_utc = [string]$row.create_time_utc
                                update_time_utc = [string]$row.update_time_utc
                            }
                        }
                    }
                }
            }
        }
    }
    catch {
        # A metadata failure must never break search.
        $conversationMeta = @{}
    }

    function Convert-HMAscii([string]$Value) {
        $v = $Value
        $v = $v.Replace("č","c").Replace("Č","C")
        $v = $v.Replace("ć","c").Replace("Ć","C")
        $v = $v.Replace("š","s").Replace("Š","S")
        $v = $v.Replace("ž","z").Replace("Ž","Z")
        $v = $v.Replace("đ","dj").Replace("Đ","Dj")
        return $v
    }

    function Get-HMVariants([string]$Value) {
        $variants = @($Value)
        $ascii = Convert-HMAscii $Value

        if ($ascii -ne $Value) {
            $variants += $ascii
        }

        return @($variants | Select-Object -Unique)
    }

    function Get-HMTokens([string]$Value) {
        return @(
            [regex]::Matches(
                $Value,
                '[\p{L}\p{Nd}_]+(?:[-_.][\p{L}\p{Nd}_]+)*'
            ) |
            ForEach-Object { $_.Value } |
            Where-Object { $_.Length -ge 2 } |
            Select-Object -Unique
        )
    }

    function Test-HMAnchor([string]$Token) {
        if ($Token -match '\d') { return $true }
        if ($Token -match '_')  { return $true }

        if ($Token -cmatch '^[A-Z]{2,12}$') {
            return $true
        }

        if ($Token -cmatch '^[A-Z][a-z]+[A-Z][A-Za-z]*$') {
            return $true
        }

        if ($Token -match '[-.]' -and $Token -cmatch '[A-Z]') {
            return $true
        }

        return $false
    }

    function Test-HMStopWord([string]$Token) {
        $stop = @(
            "ovo","ono","taj","ta","to",
            "koji","koja","koje",
            "sam","samo","onda","kako",
            "neki","neka","neko",
            "ali","ili","dok",
            "with","this","that","from","into","next"
        )

        return ($stop -contains $Token.ToLowerInvariant())
    }

    function Search-HMConcept([string]$Concept) {
        $rows = @()

        foreach ($variant in @(Get-HMVariants $Concept)) {
            $json = & $global:HM_PYTHON -B $cli search `
                --db $db `
                $variant `
                --scope visible `
                --limit 10000 `
                --json

            if ($LASTEXITCODE -ne 0) {
                throw "History Miner search failed for: $variant"
            }

            $result = $json | ConvertFrom-Json

            foreach ($hit in @($result.hits)) {
                $rows += [pscustomobject]@{
                    conversation_id    = [string]$hit.conversation_id
                    message_version_id = [string]$hit.message_version_id
                    evidence_class     = [string]$hit.evidence_class
                    snippet            = [string]$hit.snippet
                    match_term         = $Concept
                }
            }
        }

        return @(
            $rows |
            Sort-Object conversation_id, message_version_id -Unique
        )
    }

    function Get-HMIds([object[]]$Rows) {
        return @(
            $Rows |
            Select-Object -ExpandProperty conversation_id |
            Select-Object -Unique
        )
    }

    # HM_SEARCH_V2_4_COMPACT_DISPLAY
    function Write-HMCompactResults(
        [object[]]$Rows
    ) {
        $shown = @($Rows | Select-Object -First 10)

        # Remember the same order that was just shown to the user.
        $global:HM_LAST_RESULTS = @($shown)
        $n = 0

        foreach ($row in $shown) {
            $n++

            $title = [string]$row.title

            if ([string]::IsNullOrWhiteSpace($title)) {
                $title = "(untitled)"
            }

            $updatedDisplay = [string]$row.updated_utc

            if (-not [string]::IsNullOrWhiteSpace($updatedDisplay)) {
                try {
                    $updatedDisplay = (
                        [datetimeoffset]::Parse($updatedDisplay)
                    ).ToLocalTime().ToString("yyyy-MM-dd HH:mm")
                }
                catch {
                }
            }

            if ([string]::IsNullOrWhiteSpace($updatedDisplay)) {
                $updatedDisplay = "N/A"
            }

            if ($row.PSObject.Properties.Name -contains "matched_terms") {
                $reason = "terms=$($row.matched_terms); phrases=$($row.phrase_matches); same_message=$($row.same_message_matches); user=$($row.user_term_matches)"
            }
            else {
                $reason = "anchors=$($row.anchors)"

                if (-not [string]::IsNullOrWhiteSpace([string]$row.context_found)) {
                    $reason += "; context=$($row.context_found)"
                }
            }

            $snippet = [regex]::Replace(
                [string]$row.snippets,
                '\s+',
                ' '
            ).Trim()

            if ($snippet.Length -gt 260) {
                $snippet = $snippet.Substring(0, 257) + "..."
            }

            Write-Host "[$n] $title"
            Write-Host "    updated(local): $updatedDisplay"
            Write-Host "    id: $($row.conversation_id)"
            Write-Host "    match: $reason"

            if (-not [string]::IsNullOrWhiteSpace($snippet)) {
                Write-Host "    $snippet"
            }

            Write-Host ""
        }
    }
    function Show-HMTechnicalResults(
        [string[]]$CandidateIds,
        [string[]]$RequiredTerms,
        [string[]]$ContextTerms,
        [hashtable]$HitsByTerm,
        [string]$Mode
    ) {
        $output = @()

        foreach ($cid in $CandidateIds) {
            $requiredHitCount = 0
            $userRequiredTerms = 0
            $contextMatched = @()
            $snippets = @()

            foreach ($term in $RequiredTerms) {
                $rows = @(
                    $HitsByTerm[$term] |
                    Where-Object { $_.conversation_id -eq $cid }
                )

                $requiredHitCount += $rows.Count

                if (@(
                    $rows |
                    Where-Object { $_.evidence_class -eq "user-authored" }
                ).Count -gt 0) {
                    $userRequiredTerms++
                }

                $best = @(
                    $rows |
                    Sort-Object `
                        @{Expression={
                            if ($_.evidence_class -eq "user-authored") { 0 }
                            else { 1 }
                        }},
                        message_version_id |
                    Select-Object -First 1
                )

                if ($best.Count -gt 0) {
                    $snippets += "[$term | $($best[0].evidence_class)] $($best[0].snippet)"
                }
            }

            foreach ($term in $ContextTerms) {
                if (-not $HitsByTerm.ContainsKey($term)) {
                    continue
                }

                $rows = @(
                    $HitsByTerm[$term] |
                    Where-Object { $_.conversation_id -eq $cid }
                )

                if ($rows.Count -gt 0) {
                    $contextMatched += $term
                }
            }

            $title = ""
            $createdUtc = ""
            $updatedUtc = ""

            if ($conversationMeta.ContainsKey($cid)) {
                $title      = [string]$conversationMeta[$cid].title
                $createdUtc = [string]$conversationMeta[$cid].create_time_utc
                $updatedUtc = [string]$conversationMeta[$cid].update_time_utc
            }

            $output += [pscustomobject]@{
                conversation_id     = $cid
                title               = $title
                updated_utc         = $updatedUtc
                created_utc         = $createdUtc
                context_matches     = $contextMatched.Count
                user_anchor_matches = $userRequiredTerms
                anchor_hits         = $requiredHitCount
                anchors             = ($RequiredTerms -join ", ")
                context_found       = ($contextMatched -join ", ")
                snippets            = ($snippets -join "`n---`n")
            }
        }

        $ranked = @(
            $output |
            Sort-Object `
                @{Expression="context_matches";Descending=$true},
                @{Expression="user_anchor_matches";Descending=$true},
                @{Expression="anchor_hits";Descending=$true},
                @{Expression="conversation_id";Descending=$false}
        )

        Write-Host ""
        Write-Host "Conversations found: $($ranked.Count) [$Mode]"
        Write-Host ""

        Write-HMCompactResults @($ranked)

        if ($ranked.Count -gt 10) {
            Write-Host "Showing the first 10 of $($ranked.Count) conversations."
        }
    }

    function Show-HMNaturalResults(
        [string[]]$CandidateIds,
        [string[]]$Terms,
        [string[]]$PhraseTerms,
        [hashtable]$HitsByTerm,
        [hashtable]$PhraseHitsByTerm,
        [int]$MinimumMatches,
        [string]$Mode
    ) {
        $output = @()

        foreach ($cid in $CandidateIds) {
            $matched = @()
            $userMatched = @()
            $snippets = @()
            $messageMap = @{}

            foreach ($term in $Terms) {
                $rows = @(
                    $HitsByTerm[$term] |
                    Where-Object { $_.conversation_id -eq $cid }
                )

                if ($rows.Count -eq 0) {
                    continue
                }

                $matched += $term

                if (@(
                    $rows |
                    Where-Object { $_.evidence_class -eq "user-authored" }
                ).Count -gt 0) {
                    $userMatched += $term
                }

                foreach ($row in $rows) {
                    $mid = [string]$row.message_version_id

                    if ([string]::IsNullOrWhiteSpace($mid)) {
                        continue
                    }

                    if (-not $messageMap.ContainsKey($mid)) {
                        $messageMap[$mid] = @()
                    }

                    $current = @($messageMap[$mid])
                    $messageMap[$mid] = @(
                        $current + $term |
                        Select-Object -Unique
                    )
                }

                if ($snippets.Count -lt 4) {
                    $best = @(
                        $rows |
                        Sort-Object `
                            @{Expression={
                                if ($_.evidence_class -eq "user-authored") { 0 }
                                else { 1 }
                            }},
                            message_version_id |
                        Select-Object -First 1
                    )

                    if ($best.Count -gt 0) {
                        $snippets += "[$term | $($best[0].evidence_class)] $($best[0].snippet)"
                    }
                }
            }

            if ($matched.Count -lt $MinimumMatches) {
                continue
            }

            $sameMessageMatches = 0

            foreach ($mid in $messageMap.Keys) {
                $count = @(
                    $messageMap[$mid] |
                    Select-Object -Unique
                ).Count

                if ($count -gt $sameMessageMatches) {
                    $sameMessageMatches = $count
                }
            }

            $phraseMatches = 0
            $phrasesFound = @()

            foreach ($phrase in $PhraseTerms) {
                if (-not $PhraseHitsByTerm.ContainsKey($phrase)) {
                    continue
                }

                $rows = @(
                    $PhraseHitsByTerm[$phrase] |
                    Where-Object { $_.conversation_id -eq $cid }
                )

                if ($rows.Count -gt 0) {
                    $phraseMatches++
                    $phrasesFound += $phrase
                }
            }

            $title = ""
            $createdUtc = ""
            $updatedUtc = ""

            if ($conversationMeta.ContainsKey($cid)) {
                $title      = [string]$conversationMeta[$cid].title
                $createdUtc = [string]$conversationMeta[$cid].create_time_utc
                $updatedUtc = [string]$conversationMeta[$cid].update_time_utc
            }

            $output += [pscustomobject]@{
                conversation_id      = $cid
                title                = $title
                updated_utc          = $updatedUtc
                created_utc          = $createdUtc
                matched_terms        = $matched.Count
                phrase_matches       = $phraseMatches
                same_message_matches = $sameMessageMatches
                user_term_matches    = $userMatched.Count
                terms_found          = ($matched -join ", ")
                phrases_found        = ($phrasesFound -join " | ")
                snippets             = ($snippets -join "`n---`n")
            }
        }

        $ranked = @(
            $output |
            Sort-Object `
                @{Expression="matched_terms";Descending=$true},
                @{Expression="phrase_matches";Descending=$true},
                @{Expression="same_message_matches";Descending=$true},
                @{Expression="user_term_matches";Descending=$true},
                @{Expression="conversation_id";Descending=$false}
        )

        if ($ranked.Count -eq 0) {
            Write-Host "No conversation has enough shared lexical evidence."
            return
        }

                # HM_SEARCH_V2_1_STRONGEST_TIER
        # If a stronger lexical tier exists, weaker candidates are not shown.
        $bestMatchedTerms = [int]$ranked[0].matched_terms

        $ranked = @(
            $ranked |
            Where-Object {
                [int]$_.matched_terms -eq $bestMatchedTerms
            }
        )

        # HM_SEARCH_V2_2_STRONGEST_PHRASE_TIER
        # Within the best lexical tier, prefer the strongest ordered-phrase evidence.
        $bestPhraseMatches = @(
            $ranked |
            Measure-Object -Property phrase_matches -Maximum
        )[0].Maximum

        if ([int]$bestPhraseMatches -gt 0) {
            $ranked = @(
                $ranked |
                Where-Object {
                    [int]$_.phrase_matches -eq [int]$bestPhraseMatches
                }
            )
        }
Write-Host ""
        Write-Host "Conversations found: $($ranked.Count) [$Mode; minimum=$MinimumMatches]"
        Write-Host ""

        Write-HMCompactResults @($ranked)

        if ($ranked.Count -gt 10) {
            Write-Host "Showing the first 10 of $($ranked.Count) conversations."
        }
    }

    function Invoke-HMNaturalSearch(
        [string[]]$NaturalTerms,
        [string]$Mode
    ) {
        $terms = @(
            $NaturalTerms |
            Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
            Select-Object -Unique
        )

        if ($terms.Count -eq 0) {
            Write-Host "No valid terms for natural-language search."
            return
        }

        $hitsByTerm = @{}
        $foundTerms = @()
        $missingTerms = @()

        foreach ($term in $terms) {
            $rows = @(Search-HMConcept $term)
            $hitsByTerm[$term] = $rows

            if ($rows.Count -gt 0) {
                $foundTerms += $term
            }
            else {
                $missingTerms += $term
            }
        }

        if ($missingTerms.Count -gt 0) {
            Write-Host "Terms not found: $($missingTerms -join ', ')"
        }

        if ($terms.Count -eq 1) {
            $minimumMatches = 1
        }
        else {
            $minimumMatches = [Math]::Max(
                2,
                [int][Math]::Ceiling($terms.Count * 0.60)
            )
        }

        if ($foundTerms.Count -lt $minimumMatches) {
            Write-Host "Not enough lexical evidence."
            Write-Host "Terms found: $($foundTerms.Count)/$($terms.Count); minimum required: $minimumMatches"

            if ($foundTerms.Count -gt 0) {
                Write-Host "Found terms: $($foundTerms -join ', ')"
            }

            return
        }

        $candidateIds = @(
            @(
                foreach ($term in $foundTerms) {
                    foreach ($id in @(Get-HMIds $hitsByTerm[$term])) {
                        $id
                    }
                }
            ) |
            Select-Object -Unique
        )

        $phraseTerms = @()
        $phraseHitsByTerm = @{}

        if ($terms.Count -ge 2) {
            for ($i = 0; $i -lt ($terms.Count - 1); $i++) {
                $left  = $terms[$i]
                $right = $terms[$i + 1]

                if (
                    $foundTerms -contains $left -and
                    $foundTerms -contains $right
                ) {
                    $phrase = "$left $right"

                    if (-not ($phraseTerms -contains $phrase)) {
                        $phraseTerms += $phrase
                        $phraseHitsByTerm[$phrase] = @(Search-HMConcept $phrase)
                    }
                }
            }
        }

        Show-HMNaturalResults `
            $candidateIds `
            $foundTerms `
            $phraseTerms `
            $hitsByTerm `
            $phraseHitsByTerm `
            $minimumMatches `
            $Mode
    }

    # 1. Strongest evidence: exact ordered phrase.
    $exactHits = @(Search-HMConcept $text)

    if ($exactHits.Count -gt 0) {
        $exactTable = @{}
        $exactTable[$text] = $exactHits
        $ids = @(Get-HMIds $exactHits)

        Show-HMTechnicalResults `
            $ids `
            @($text) `
            @() `
            $exactTable `
            "exact-phrase"

        return
    }

    $tokens = @(Get-HMTokens $text)

    if ($tokens.Count -eq 0) {
        Write-Host "No valid search terms."
        return
    }

    $anchors = @(
        $tokens |
        Where-Object { Test-HMAnchor $_ }
    )

    $context = @(
        $tokens |
        Where-Object {
            -not (Test-HMAnchor $_) -and
            -not (Test-HMStopWord $_) -and
            $_.Length -ge 3
        }
    )

    # 2. Technical anchor mode.
    if ($anchors.Count -gt 0) {
        $hitsByTerm = @{}
        $foundAnchors = @()
        $missingAnchors = @()
        $commonIds = $null

        foreach ($term in $anchors) {
            $rows = @(Search-HMConcept $term)
            $hitsByTerm[$term] = $rows

            if ($rows.Count -eq 0) {
                $missingAnchors += $term
                continue
            }

            $foundAnchors += $term
            $ids = @(Get-HMIds $rows)

            if ($null -eq $commonIds) {
                $commonIds = @($ids)
            }
            else {
                $commonIds = @(
                    $commonIds |
                    Where-Object { $ids -contains $_ }
                )
            }
        }

        if ($foundAnchors.Count -eq 0) {
            Write-Host "Technical terms not found: $($missingAnchors -join ', ')"

            if ($context.Count -eq 0) {
                Write-Host "No hits for technical term: $($anchors -join ', ')"
                return
            }

            Write-Host "Falling back to natural-language context search."
            Invoke-HMNaturalSearch $context "context-fallback"
            return
        }

        if (@($commonIds).Count -eq 0) {
            Write-Host "The found anchor terms do not occur in the same conversation: $($foundAnchors -join ', ')"
            return
        }

        if ($missingAnchors.Count -gt 0) {
            Write-Host "Technical terms not found: $($missingAnchors -join ', ')"
            Write-Host "Results use the anchors that were found: $($foundAnchors -join ', ')"
        }

        foreach ($term in @($context | Select-Object -First 8)) {
            $hitsByTerm[$term] = @(Search-HMConcept $term)
        }

        Show-HMTechnicalResults `
            @($commonIds) `
            @($foundAnchors) `
            @($context | Select-Object -First 8) `
            $hitsByTerm `
            "technical-anchor"

        return
    }

    # 3. No technical anchors: tolerant conversation-level lexical ranking.
    $naturalTerms = @($context)

    if ($naturalTerms.Count -eq 0) {
        $naturalTerms = @($tokens)
    }

    Invoke-HMNaturalSearch $naturalTerms "natural-ranked"

}
