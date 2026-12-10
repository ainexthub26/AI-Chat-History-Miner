# AI-Chat-History-Miner - Windows installer (per user, no admin rights)
# Copyright (C) 2026 Vladimir Curcin - AGPL-3.0
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
Write-Host 'AI-Chat-History-Miner - install' -ForegroundColor Cyan

$py = Join-Path $root 'python\python.exe'
$pyw = Join-Path $root 'python\pythonw.exe'
$start = Join-Path $root 'Start-HistoryMiner.ps1'
$startUI = Join-Path $root 'Start-HistoryMiner-UI.vbs'
foreach ($f in $py, $pyw, $start, $startUI, (Join-Path $root 'powershell\hm.ps1'), (Join-Path $root 'history-miner\scripts\history_miner_ui.py')) {
    if (-not (Test-Path -LiteralPath $f)) { Write-Host "Missing file: $f" -ForegroundColor Red; Write-Host 'Extract the whole ZIP first, then run Install.bat again.'; exit 1 }
}

# Files from a downloaded ZIP are marked as "from the internet"; remove that mark.
Get-ChildItem -LiteralPath $root -Recurse -File | Unblock-File

# Use PowerShell 7 if installed, otherwise the built-in Windows PowerShell.
$shell = (Get-Command pwsh.exe -ErrorAction SilentlyContinue).Source
if (-not $shell) { $shell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe' }

$quoted = $start.Replace("'", "''")
$lnkArgs = "-NoExit -NoProfile -ExecutionPolicy Bypass -Command "". '$quoted'"""

$wsh = New-Object -ComObject WScript.Shell
$shortcuts = @(
    @{
        Name = 'AI Chat History Miner'
        Target = Join-Path $env:SystemRoot 'System32\wscript.exe'
        Arguments = "`"$startUI`""
        Description = 'Search and read your ChatGPT history in the browser'
    },
    @{
        Name = 'AI Chat History Miner (terminal)'
        Target = $shell
        Arguments = $lnkArgs
        Description = 'Open PowerShell with the hm command loaded'
    }
)
foreach ($folder in 'Desktop','Programs') {
    foreach ($shortcut in $shortcuts) {
        $lnkPath = Join-Path ([Environment]::GetFolderPath($folder)) "$($shortcut.Name).lnk"
        $lnk = $wsh.CreateShortcut($lnkPath)
        $lnk.TargetPath = $shortcut.Target
        $lnk.Arguments = $shortcut.Arguments
        $lnk.WorkingDirectory = $root
        $lnk.IconLocation = "$py,0"
        $lnk.Description = $shortcut.Description
        $lnk.Save()
        Write-Host "Shortcut created: $lnkPath" -ForegroundColor Green
    }
}

& $py -B -c "import sqlite3,sys; print('Bundled Python', sys.version.split()[0], '/ SQLite', sqlite3.sqlite_version)"
Write-Host ''
Write-Host 'Done. Open "AI Chat History Miner" from your Desktop or Start menu.' -ForegroundColor Cyan
