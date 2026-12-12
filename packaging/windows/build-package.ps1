# AI-Chat-History-Miner - builds the self-contained Windows x64 package
# Copyright (C) 2026 Vladimir Curcin - AGPL-3.0
# Run from anywhere:  pwsh -File packaging\windows\build-package.ps1
# Output: dist\AI-Chat-History-Miner-<version>-Windows-x64.zip
param(
    [string]$Version = '0.2.0',
    [string]$PythonVersion = '3.14.11',
    [string]$PythonSha256 = '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964'
)
$ErrorActionPreference = 'Stop'
$repo  = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$dist  = Join-Path $repo 'dist'
$name  = 'AI-Chat-History-Miner'
$stage = Join-Path $dist $name
$zip   = Join-Path $dist "$name-$Version-Windows-x64.zip"
$cache = Join-Path $dist "python-$PythonVersion-embed-amd64.zip"

New-Item -ItemType Directory -Force -Path $dist | Out-Null
if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
if (Test-Path -LiteralPath $zip)   { Remove-Item -LiteralPath $zip -Force }

Write-Host "[1/5] Python $PythonVersion embeddable"
if (-not (Test-Path -LiteralPath $cache)) {
    $url = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip"
    Invoke-WebRequest -Uri $url -OutFile $cache -UseBasicParsing
}
$hash = (Get-FileHash -LiteralPath $cache -Algorithm SHA256).Hash.ToLowerInvariant()
if ($hash -ne $PythonSha256.ToLowerInvariant()) {
    Remove-Item -LiteralPath $cache -Force
    throw "SHA-256 mismatch for the Python download. Expected $PythonSha256, got $hash"
}
Write-Host "      SHA-256 OK"

Write-Host "[2/5] Assembling $stage"
$py = Join-Path $stage 'python'
Expand-Archive -LiteralPath $cache -DestinationPath $py
$pth = Get-ChildItem -LiteralPath $py -Filter 'python*._pth' | Select-Object -First 1
Add-Content -LiteralPath $pth.FullName -Value '..\history-miner\scripts'
New-Item -ItemType Directory -Force -Path (Join-Path $stage 'history-miner'),(Join-Path $stage 'powershell') | Out-Null
foreach ($d in 'scripts','references') {
    Copy-Item -LiteralPath (Join-Path $repo "history-miner\$d") -Destination (Join-Path $stage 'history-miner') -Recurse
}
Copy-Item -LiteralPath (Join-Path $repo 'history-miner\SKILL.md') -Destination (Join-Path $stage 'history-miner')
Copy-Item -LiteralPath (Join-Path $repo 'powershell\hm.ps1') -Destination (Join-Path $stage 'powershell')
foreach ($f in 'README.md','LICENSE') { Copy-Item -LiteralPath (Join-Path $repo $f) -Destination $stage }
$docs = New-Item -ItemType Directory -Path (Join-Path $stage 'docs')
foreach ($f in 'screenshot-windows.png','screenshot-web-search.png','screenshot-web-conversation.png','screenshot-web-import.png') {
    Copy-Item -LiteralPath (Join-Path $repo "docs\$f") -Destination $docs.FullName
}
foreach ($f in 'Install.bat','Install.ps1','Uninstall.bat','Uninstall.ps1','Start-HistoryMiner.ps1','Start-HistoryMiner-UI.vbs','START-HERE.txt') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $f) -Destination $stage
}
Get-ChildItem -LiteralPath $stage -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force

$pyExe = Join-Path $py 'python.exe'
Write-Host "[3/5] Bundled Python self-check"
& $pyExe -B -c "import sqlite3,sys; c=sqlite3.connect(':memory:'); c.execute('create virtual table t using fts5(x)'); print('Python', sys.version.split()[0], 'SQLite', sqlite3.sqlite_version, 'FTS5 OK')"
if ($LASTEXITCODE -ne 0) { throw 'Bundled Python self-check failed' }
& $pyExe -B (Join-Path $stage 'history-miner\scripts\history_miner.py') --help | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'history_miner.py does not start with the bundled Python' }

Write-Host "[4/5] Full test suite with the bundled Python"
$hmDir = Join-Path $repo 'history-miner'
$code = "import sys, unittest; r = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover('tests', top_level_dir='.')); sys.exit(0 if r.wasSuccessful() else 1)"
Push-Location $hmDir
try { & $pyExe -B -c $code } finally { Pop-Location }
if ($LASTEXITCODE -ne 0) { throw 'Tests failed with the bundled Python' }

# Tests and self-checks can leave bytecode behind; ship sources only.
Get-ChildItem -LiteralPath $stage -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
# Filter with Where-Object: Windows PowerShell 5.1 ignores -Include together with -LiteralPath.
$leftovers = @(Get-ChildItem -LiteralPath $stage -Recurse -File |
    Where-Object { $_.Extension -eq '.pyc' -or $_.Name -eq 'RELEASE_NOTES.md' })
if ($leftovers.Count -gt 0) { throw "Stage still contains .pyc files or RELEASE_NOTES.md: $($leftovers.FullName -join ', ')" }

Write-Host "[5/5] Creating $zip"
# Entries are added one by one with '/' separators: in Windows PowerShell 5.1 both Compress-Archive and
# ZipFile.CreateFromDirectory write '\' into entry names, which breaks unzip tools on Linux and macOS.
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$stageFull = (Get-Item -LiteralPath $stage).FullName.TrimEnd('\')
$archive = [System.IO.Compression.ZipFile]::Open($zip, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($file in Get-ChildItem -LiteralPath $stageFull -Recurse -File) {
        # Files sit at the ZIP's root: Windows "Extract All" then gives one folder named like the ZIP.
        $entry = $file.FullName.Substring($stageFull.Length + 1).Replace('\', '/')
        [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $file.FullName, $entry,
            [System.IO.Compression.CompressionLevel]::Optimal)
    }
} finally { $archive.Dispose() }
$archive = [System.IO.Compression.ZipFile]::OpenRead($zip)
try { $bad = @($archive.Entries | Where-Object { $_.FullName.Contains('\') }) } finally { $archive.Dispose() }
if ($bad.Count -gt 0) { throw "ZIP entry names contain '\': $($bad[0].FullName)" }
$size = [math]::Round((Get-Item -LiteralPath $zip).Length / 1MB, 1)
$sha  = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash
Write-Host ''
Write-Host "PACKAGE=OK  $zip  ($size MB)" -ForegroundColor Green
Write-Host "SHA256=$sha"
