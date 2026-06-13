<#
  ==========================================================================
  Htop for Windows - simple installer (no extra tools required)
  --------------------------------------------------------------------------
  * Copies HtopWindows.exe to %LOCALAPPDATA%\Programs\HtopWindows
  * Creates Start-Menu and Desktop shortcuts
  * Registers an "Add/Remove Programs" entry with an uninstaller
  * Optionally starts the app at login

  USAGE (right-click -> Run with PowerShell, or):
      powershell -ExecutionPolicy Bypass -File Install-HtopWindows.ps1
  Uninstall later from "Apps & features", or run:
      powershell -ExecutionPolicy Bypass -File Install-HtopWindows.ps1 -Uninstall
  ==========================================================================
#>
param(
    [switch]$Uninstall,
    [switch]$StartAtLogin
)

$ErrorActionPreference = "Stop"
$AppName    = "HtopWindows"
$DisplayName= "Htop for Windows"
$Version    = "1.0.0"
$Publisher  = "Ahmed Bayoumi"
$InstallDir = Join-Path $env:LOCALAPPDATA "Programs\$AppName"
$ExeName    = "HtopWindows.exe"
$RegPath    = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$AppName"
$RunKey     = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$StartMenu  = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\$DisplayName.lnk"
$StartMenuUn= Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Uninstall $DisplayName.lnk"
$DesktopLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "$DisplayName.lnk"

function New-Shortcut($linkPath, $target) {
    $sh = New-Object -ComObject WScript.Shell
    $sc = $sh.CreateShortcut($linkPath)
    $sc.TargetPath = $target
    $sc.WorkingDirectory = Split-Path $target
    $sc.IconLocation = $target
    $sc.Description = $DisplayName
    $sc.Save()
}

if ($Uninstall) {
    Write-Host "Uninstalling $DisplayName ..." -ForegroundColor Yellow
    Get-Process -Name $AppName -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Remove-Item $StartMenu  -ErrorAction SilentlyContinue
    Remove-Item $StartMenuUn -ErrorAction SilentlyContinue
    Remove-Item $DesktopLnk -ErrorAction SilentlyContinue
    Remove-Item $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $RegPath -Recurse -Force -ErrorAction SilentlyContinue
    Remove-ItemProperty -Path $RunKey -Name $AppName -ErrorAction SilentlyContinue
    Write-Host "Done. (Your settings in %APPDATA%\$AppName were left intact.)" -ForegroundColor Green
    return
}

# ---- locate the exe next to this script (dist\ or same folder) ----
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$src  = @(
    (Join-Path $here $ExeName),
    (Join-Path $here "..\app\dist\$ExeName"),
    (Join-Path $here "dist\$ExeName")
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $src) {
    Write-Host "Could not find $ExeName." -ForegroundColor Red
    Write-Host "Build it first:  app\build_exe.bat   (creates app\dist\$ExeName)" -ForegroundColor Red
    return
}

Write-Host "Installing $DisplayName $Version ..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Copy-Item $src (Join-Path $InstallDir $ExeName) -Force
$target = Join-Path $InstallDir $ExeName

New-Shortcut $StartMenu  $target
New-Shortcut $DesktopLnk $target

# copy the uninstaller (and installer) into the install folder
Copy-Item $MyInvocation.MyCommand.Path (Join-Path $InstallDir "Install-HtopWindows.ps1") -Force
foreach ($f in @("Uninstall-HtopWindows.ps1", "Uninstall.bat")) {
    $u = Join-Path $here $f
    if (Test-Path $u) { Copy-Item $u (Join-Path $InstallDir $f) -Force }
}
$uninstaller = Join-Path $InstallDir "Uninstall-HtopWindows.ps1"

# Start-Menu "Uninstall" shortcut (points at the uninstaller, app icon)
$sh = New-Object -ComObject WScript.Shell
$sc = $sh.CreateShortcut($StartMenuUn)
$sc.TargetPath = "powershell.exe"
$sc.Arguments  = "-NoProfile -ExecutionPolicy Bypass -File `"$uninstaller`""
$sc.WorkingDirectory = $InstallDir
$sc.IconLocation = $target
$sc.Description = "Uninstall $DisplayName"
$sc.Save()

# Add/Remove Programs entry -> standalone uninstaller
New-Item -Path $RegPath -Force | Out-Null
$uninstallCmd = "powershell -NoProfile -ExecutionPolicy Bypass -File `"$uninstaller`""
Set-ItemProperty $RegPath DisplayName     $DisplayName
Set-ItemProperty $RegPath DisplayVersion  $Version
Set-ItemProperty $RegPath Publisher        $Publisher
Set-ItemProperty $RegPath DisplayIcon      $target
Set-ItemProperty $RegPath InstallLocation  $InstallDir
Set-ItemProperty $RegPath UninstallString  $uninstallCmd
Set-ItemProperty $RegPath NoModify 1 -Type DWord
Set-ItemProperty $RegPath NoRepair 1 -Type DWord

if ($StartAtLogin) {
    Set-ItemProperty $RunKey $AppName "`"$target`""
    Write-Host "Configured to start at login." -ForegroundColor Green
}

Write-Host ""
Write-Host "Installed to: $InstallDir" -ForegroundColor Green
Write-Host "Start Menu + Desktop shortcuts created (incl. an Uninstall entry)." -ForegroundColor Green
Write-Host "Uninstall anytime from 'Apps & features', the Start-Menu Uninstall" -ForegroundColor Green
Write-Host "shortcut, or installer\Uninstall.bat." -ForegroundColor Green
Write-Host "Launch it now from the Desktop shortcut, or run:" -ForegroundColor Green
Write-Host "    `"$target`"" -ForegroundColor Green
