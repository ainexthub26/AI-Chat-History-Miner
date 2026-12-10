# AI-Chat-History-Miner - removes shortcuts (keeps your data)
foreach ($folder in 'Desktop','Programs') {
    foreach ($name in 'AI Chat History Miner.lnk','AI Chat History Miner (terminal).lnk') {
        $shortcut = Join-Path ([Environment]::GetFolderPath($folder)) $name
        if (Test-Path -LiteralPath $shortcut) {
            Remove-Item -LiteralPath $shortcut
            Write-Host "Removed: $shortcut"
        }
    }
}
$data = if ($env:HISTORY_MINER_HOME) { $env:HISTORY_MINER_HOME } else { Join-Path $HOME 'HistoryMiner' }
Write-Host ''
Write-Host 'Shortcuts removed. To finish, delete this program folder:'
Write-Host "  $PSScriptRoot"
Write-Host 'Your imported history is kept here (delete it yourself if you no longer need it):'
Write-Host "  $data"
