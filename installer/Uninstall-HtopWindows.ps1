<#
  ==========================================================================
  Htop for Windows - standalone uninstaller
  --------------------------------------------------------------------------
  Removes the app, its shortcuts, the "Apps & features" entry and the
  start-at-login entry. Works whether the app was installed with
  Install-HtopWindows.ps1 (this folder) or copied there manually.

  USAGE: right-click -> Run with PowerShell, or double-click Uninstall.bat,
         or:  powershell -ExecutionPolicy Bypass -File Uninstall-HtopWindows.ps1

  By default your personal settings in %APPDATA%\HtopWindows are kept.
  Add  -PurgeSettings  to delete those too.
  ==========================================================================
#>
param(
    [switch]$PurgeSettings,
    [string]$FromTemp        # internal: set when re-launched from %TEMP% to
)                            # delete an install dir that contained this script

$ErrorActionPreference = "SilentlyContinue"
$AppName     = "HtopWindows"
$DisplayName = "Htop for Windows"
$InstallDir  = Join-Path $env:LOCALAPPDATA "Programs\$AppName"

# --- second stage: invoked from %TEMP% to remove the install folder ---
if ($FromTemp) {
    Start-Sleep -Milliseconds 600
    Remove-Item $FromTemp -Recurse -Force -ErrorAction SilentlyContinue
    if ($PurgeSettings) {
        Remove-Item (Join-Path $env:APPDATA $AppName) -Recurse -Force -ErrorAction SilentlyContinue
    }
    return
}
$RegPath     = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$AppName"
$RunKey      = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$StartMenu   = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\$DisplayName.lnk"
$StartMenuUn = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Uninstall $DisplayName.lnk"
$DesktopLnk  = Join-Path ([Environment]::GetFolderPath("Desktop")) "$DisplayName.lnk"

Write-Host "Uninstalling $DisplayName ..." -ForegroundColor Yellow

# 1. stop the app if it is running
Get-Process -Name $AppName -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

# 2. remove shortcuts
Remove-Item $StartMenu, $StartMenuUn, $DesktopLnk -Force -ErrorAction SilentlyContinue

# 3. remove autostart + Apps&features registration
Remove-ItemProperty -Path $RunKey -Name $AppName -ErrorAction SilentlyContinue
Remove-Item $RegPath -Recurse -Force -ErrorAction SilentlyContinue

# 4. remove the installed files. Because this script may live INSIDE the
#    install folder, copy ourselves to a temp spot and delete from there.
if (Test-Path $InstallDir) {
    $self = $MyInvocation.MyCommand.Path
    if ($self -and $self.StartsWith($InstallDir, [StringComparison]::OrdinalIgnoreCase)) {
        $tmp = Join-Path $env:TEMP "htop_uninstall_$([System.Guid]::NewGuid().ToString('N')).ps1"
        Copy-Item $self $tmp -Force
        $args = "-ExecutionPolicy Bypass -File `"$tmp`" -FromTemp `"$InstallDir`""
        if ($PurgeSettings) { $args += " -PurgeSettings" }
        Start-Process powershell -ArgumentList $args
        return
    }
    Remove-Item $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
}

if ($PurgeSettings) {
    Remove-Item (Join-Path $env:APPDATA $AppName) -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "Settings removed." -ForegroundColor Green
} else {
    Write-Host "Settings in %APPDATA%\$AppName were kept (use -PurgeSettings to delete)." -ForegroundColor DarkGray
}
Write-Host "$DisplayName has been uninstalled." -ForegroundColor Green
