# Installs DataHarvest Pro per-user (no Administrator privileges required)
# Copies the portable build to %LOCALAPPDATA%\Programs\DataHarvestPro and creates Desktop + Start Menu shortcuts.

$ErrorActionPreference = "Stop"
$SourceDir = Join-Path $PSScriptRoot "..\dist\DataHarvestPro"
if (-not (Test-Path (Join-Path $SourceDir "DataHarvestPro.exe"))) {
    Write-Error "Portable build not found at $SourceDir. Run '.\.venv\Scripts\python.exe packaging\build_windows.py' first."
}

$InstallDir = Join-Path $env:LOCALAPPDATA "Programs\DataHarvestPro"
Write-Host "Installing DataHarvest Pro to $InstallDir ..."
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Copy-Item -Path "$SourceDir\*" -Destination $InstallDir -Recurse -Force

$ExePath = Join-Path $InstallDir "DataHarvestPro.exe"
$WshShell = New-Object -ComObject WScript.Shell

# Desktop Shortcut
$DesktopShortcut = $WshShell.CreateShortcut((Join-Path ([Environment]::GetFolderPath("Desktop")) "DataHarvest Pro.lnk"))
$DesktopShortcut.TargetPath = $ExePath
$DesktopShortcut.WorkingDirectory = $InstallDir
$DesktopShortcut.Description = "Collect and organize public web data into Google Sheets and Excel"
$DesktopShortcut.Save()

# Start Menu Shortcut
$StartMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) "DataHarvest Pro"
New-Item -ItemType Directory -Force -Path $StartMenuDir | Out-Null
$StartShortcut = $WshShell.CreateShortcut((Join-Path $StartMenuDir "DataHarvest Pro.lnk"))
$StartShortcut.TargetPath = $ExePath
$StartShortcut.WorkingDirectory = $InstallDir
$StartShortcut.Description = "DataHarvest Pro"
$StartShortcut.Save()

Write-Host "Installed DataHarvest Pro with Desktop and Start Menu shortcuts."
