# AI-Chat-History-Miner - removes shortcuts (keeps your data)
$targets = @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'AI Chat History Miner.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'AI Chat History Miner.lnk')
)
foreach ($t in $targets) { if (Test-Path -LiteralPath $t) { Remove-Item -LiteralPath $t; Write-Host "Removed: $t" } }
$data = if ($env:HISTORY_MINER_HOME) { $env:HISTORY_MINER_HOME } else { Join-Path $HOME 'HistoryMiner' }
Write-Host ''
Write-Host 'Shortcuts removed. To finish, delete this program folder:'
Write-Host "  $PSScriptRoot"
Write-Host 'Your imported history is kept here (delete it yourself if you no longer need it):'
Write-Host "  $data"
