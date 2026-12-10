# AI-Chat-History-Miner - session launcher (opened by the shortcut)
$Host.UI.RawUI.WindowTitle = 'AI Chat History Miner'
. (Join-Path $PSScriptRoot 'powershell\hm.ps1')
Set-Location -LiteralPath $HOME
Write-Host ''
Write-Host '  AI Chat History Miner' -ForegroundColor Cyan
Write-Host '  Search your ChatGPT history offline.' -ForegroundColor DarkCyan
Write-Host ''
Write-Host '  hm update <export.zip>   import your ChatGPT export (type "hm update " and drag the ZIP into this window)'
Write-Host '  hm <search terms>        search, e.g.  hm docker volume permissions'
Write-Host '  hm open <n>              open result n in your browser'
Write-Host ''
Write-Host "  Data folder: $global:HM_HOME" -ForegroundColor DarkGray
Write-Host ''
