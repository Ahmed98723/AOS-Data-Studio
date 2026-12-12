; AOS Studio installer (Inno Setup 6) - build with build_installer.bat
#define AppName "AOS Studio"
#define AppVersion "2.0"
#define AppExe "AOS Studio.exe"

[Setup]
AppId={{7B1E5C52-4F0A-4D55-9A27-A05D5C0E2025}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=AOS
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
UninstallDisplayIcon={app}\{#AppExe}
SetupIconFile=app.ico
OutputDir=installer_output
OutputBaseFilename=AOS-Studio-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Per-user by default (no admin needed); user can choose "all users" in the dialog
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"

[Files]
Source: "dist\AOS Studio\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: "builds\*,logs\*,*.db"

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

; User data lives in %APPDATA%\AOS ETL Studio and is intentionally kept on uninstall.

