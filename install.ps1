# Install agy-change-audit as a global Antigravity plugin on Windows
$ErrorActionPreference = "Stop"

$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TargetDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\agy-change-audit"

Write-Host "Installing agy-change-audit to: $TargetDir" -ForegroundColor Cyan

New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
foreach ($sub in @("assets", "hooks", "skills\audit-changes", "src\ui")) {
    New-Item -ItemType Directory -Force -Path (Join-Path $TargetDir $sub) | Out-Null
}

Copy-Item (Join-Path $SourceDir "plugin.json") (Join-Path $TargetDir "plugin.json") -Force
Copy-Item (Join-Path $SourceDir "hooks.json") (Join-Path $TargetDir "hooks.json") -Force
Copy-Item (Join-Path $SourceDir "README.md") (Join-Path $TargetDir "README.md") -Force
Copy-Item (Join-Path $SourceDir "agy-audit.cmd") (Join-Path $TargetDir "agy-audit.cmd") -Force
Copy-Item (Join-Path $SourceDir "open_dashboard.cmd") (Join-Path $TargetDir "open_dashboard.cmd") -Force
Copy-Item (Join-Path $SourceDir "assets\logo.svg") (Join-Path $TargetDir "assets\logo.svg") -Force
Copy-Item (Join-Path $SourceDir "hooks\run_hook.cmd") (Join-Path $TargetDir "hooks\run_hook.cmd") -Force
Copy-Item (Join-Path $SourceDir "skills\audit-changes\SKILL.md") (Join-Path $TargetDir "skills\audit-changes\SKILL.md") -Force
Copy-Item (Join-Path $SourceDir "src\*.py") (Join-Path $TargetDir "src\") -Force
Copy-Item (Join-Path $SourceDir "src\ui\index.html") (Join-Path $TargetDir "src\ui\index.html") -Force

Write-Host ""
Write-Host "Installed successfully!" -ForegroundColor Green
Write-Host "  Plugin path : $TargetDir"
Write-Host "  Import past : & `"$TargetDir\agy-audit.cmd`" import"
Write-Host "  Dashboard   : & `"$TargetDir\open_dashboard.cmd`""
Write-Host "  Toggle      : Antigravity -> Plugins -> agy-change-audit"
