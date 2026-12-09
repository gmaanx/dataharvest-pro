# Cleanly removes per-user DataHarvest Pro application files and Desktop / Start Menu shortcuts.
# Preserves exported spreadsheets unless -RemoveUserData is explicitly passed.

param(
    [switch]$RemoveUserData = $false
)

$ErrorActionPreference = "SilentlyContinue"
$InstallDir = Join-Path $env:LOCALAPPDATA "Programs\DataHarvestPro"
$DesktopLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "DataHarvest Pro.lnk"
$StartMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) "DataHarvest Pro"

if (Test-Path $DesktopLnk) { Remove-Item -Force $DesktopLnk }
if (Test-Path $StartMenuDir) { Remove-Item -Recurse -Force $StartMenuDir }
if (Test-Path $InstallDir) { Remove-Item -Recurse -Force $InstallDir }

if ($RemoveUserData) {
    $AppDataDir = Join-Path $env:LOCALAPPDATA "DataHarvestPro"
    if (Test-Path $AppDataDir) { Remove-Item -Recurse -Force $AppDataDir }
    Write-Host "Uninstalled DataHarvest Pro and removed local user database/settings."
} else {
    Write-Host "Uninstalled DataHarvest Pro. Your saved exports in $env:LOCALAPPDATA\DataHarvestPro were preserved."
}
