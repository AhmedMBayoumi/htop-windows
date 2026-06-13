; ============================================================================
;  Inno Setup script for "Htop for Windows"
;  Produces a classic Setup.exe wizard installer.
;
;  How to build:
;    1. Build the exe first:   app\build_exe.bat   (creates app\dist\HtopWindows.exe)
;    2. Install Inno Setup 6:  https://jrsoftware.org/isdl.php
;    3. Open this file in Inno Setup and click Build (or run ISCC.exe on it):
;         "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" htop_windows.iss
;    4. Output installer appears in installer\Output\HtopWindows-Setup.exe
; ============================================================================

#define MyAppName "Htop for Windows"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Ahmed Bayoumi"
#define MyAppExeName "HtopWindows.exe"

[Setup]
AppId={{B2B6F0E2-9C2A-4F1E-9E3D-HTOPWIN000001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\HtopWindows
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=HtopWindows-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"
Name: "startup";     Description: "Start Htop automatically when I log in"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
; Expecting the PyInstaller one-file build at ..\app\dist\HtopWindows.exe
Source: "..\app\dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\HOW_TO_RUN.txt";           DestDir: "{app}"; Flags: ignoreversion isreadme

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; \
    ValueName: "HtopWindows"; ValueData: """{app}\{#MyAppExeName}"""; \
    Flags: uninsdeletevalue; Tasks: startup

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; \
    Flags: nowait postinstall skipifsilent
