# Scrooge McToken global uninstaller (Windows PowerShell).
#   .\uninstall.ps1         remove the CLI, keep config and free-claude-code
#   .\uninstall.ps1 -All    also remove %APPDATA%\scrooge-mctoken and the free-claude-code tool
param([switch]$All)
$ErrorActionPreference = "Stop"
$DataDir   = Join-Path $env:LOCALAPPDATA "scrooge-mctoken"
$ConfigDir = Join-Path $env:APPDATA "scrooge-mctoken"
$BinDir    = Join-Path $HOME ".local\bin"

$Projects = Join-Path $ConfigDir "projects.txt"
if ((Test-Path $Projects) -and (Get-Content $Projects)) {
    Write-Host "These projects still have Scrooge installed (run 'scrooge uninstall' in each):" -ForegroundColor Yellow
    Get-Content $Projects | ForEach-Object { "    $_" }
}

Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $BinDir "scrooge.cmd"), (Join-Path $BinDir "scrooge")
if (Test-Path $DataDir) { Remove-Item -Recurse -Force $DataDir }
Write-Host "Removed the scrooge CLI."

if ($All) {
    if (Test-Path $ConfigDir) { Remove-Item -Recurse -Force $ConfigDir }
    Write-Host "Removed $ConfigDir."
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        Stop-Process -Name fcc-server -Force -ErrorAction SilentlyContinue
        uv tool uninstall free-claude-code
        Write-Host "Removed free-claude-code. Its config and keys in ~\.fcc were kept; delete that folder yourself if unused."
    }
} else {
    Write-Host "Kept $ConfigDir and free-claude-code (use -All to remove them)."
}
