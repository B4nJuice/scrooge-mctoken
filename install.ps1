# Scrooge McToken global installer (Windows PowerShell).
#   From a clone:  .\install.ps1
#   One-liner:     irm https://raw.githubusercontent.com/B4nJuice/scrooge-mctoken/main/install.ps1 | iex
# Installs the scrooge CLI, free-claude-code via `uv tool` (if missing) and the global config.
$ErrorActionPreference = "Stop"
$RepoUrl = "https://github.com/B4nJuice/scrooge-mctoken"
$DataDir = Join-Path $env:LOCALAPPDATA "scrooge-mctoken"
$BinDir  = Join-Path $HOME ".local\bin"

function Say($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Need($cmd, $hint) { if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { throw "$cmd is required. $hint" } }

Say "Detecting environment: Windows $([Environment]::OSVersion.Version) $env:PROCESSOR_ARCHITECTURE"
Need git "https://git-scm.com/download/win"
Need claude "https://code.claude.com/docs/en/setup"
Need uv "powershell -c `"irm https://astral.sh/uv/install.ps1 | iex`""

$Src = $null
if ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot "scrooge\scrooge.py"))) { $Src = $PSScriptRoot }
if (-not $Src) {
    $Tmp = Join-Path ([IO.Path]::GetTempPath()) ("scrooge-" + [guid]::NewGuid())
    Say "Downloading $RepoUrl"
    git clone -q --depth 1 $RepoUrl $Tmp
    $Src = $Tmp
}

$Py = $null
foreach ($c in @("python", "py")) {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if ($cmd) {
        & $cmd.Source -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>$null
        if ($LASTEXITCODE -eq 0) { $Py = $cmd.Source; break }
    }
}
if (-not $Py) {
    Say "No Python >= 3.11 found; installing one with uv"
    uv python install 3.12 | Out-Null
    $Py = (uv python find 3.12).Trim()
}
Say "Using Python: $Py"

Say "Installing the scrooge CLI to $DataDir"
if (Test-Path $DataDir) { Remove-Item -Recurse -Force $DataDir }
New-Item -ItemType Directory -Force -Path $DataDir, $BinDir | Out-Null
foreach ($d in @("scrooge", "plugin", ".claude-plugin")) { Copy-Item -Recurse -Force (Join-Path $Src $d) $DataDir }
$Script = Join-Path $DataDir "scrooge\scrooge.py"
Set-Content -Encoding ASCII (Join-Path $BinDir "scrooge.cmd") "@`"$Py`" `"$Script`" %*"
# Extensionless shim for Git Bash, which Claude Code uses to run hooks on Windows.
$PyPosix = $Py -replace '\\', '/'; $ScriptPosix = $Script -replace '\\', '/'
[IO.File]::WriteAllText((Join-Path $BinDir "scrooge"), "#!/bin/sh`nexec `"$PyPosix`" `"$ScriptPosix`" `"`$@`"`n")

if (Get-Command fcc-claude -ErrorAction SilentlyContinue) { Say "free-claude-code already installed (kept as is)" }
else {
    Say "Installing free-claude-code (the local proxy to free providers)"
    uv tool install --python 3.14.10 free-claude-code
    uv tool update-shell
}

$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (($UserPath -split ";") -notcontains $BinDir) {
    [Environment]::SetEnvironmentVariable("Path", "$BinDir;$UserPath", "User")
    Say "Added $BinDir to your user PATH (open a new terminal)"
}
$env:Path = "$BinDir;$((uv tool dir --bin).Trim());$env:Path"

Say "Global setup"
& $Py $Script setup

Write-Host @"

Done. Next (in a new terminal):
  scrooge health                # full check, pings the free model
  scrooge key nvidia_nim        # optional: faster, bigger models (free key at build.nvidia.com)
  cd your-project; scrooge install
"@
