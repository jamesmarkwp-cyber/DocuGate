#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{B6F3B6C2-6A3E-4B0E-9B58-5C1D7A2E9F10}
AppName=DocuGate
AppVersion={#AppVersion}
AppPublisher=DocuGate
DefaultDirName={autopf}\DocuGate
DefaultGroupName=DocuGate
OutputDir=..\dist
OutputBaseFilename=DocuGate-Setup-{#AppVersion}
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\DocuGate.exe
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

; The records live in C:\ProgramData\DocuGate so every Windows user on this PC sees the same data.
; The uninstaller never deletes it.
[Dirs]
Name: "{commonappdata}\DocuGate"; Permissions: users-modify; Flags: uninsneveruninstall

[Files]
Source: "..\dist\DocuGate\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\DocuGate"; Filename: "{app}\DocuGate.exe"
Name: "{autodesktop}\DocuGate"; Filename: "{app}\DocuGate.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\DocuGate.exe"; Description: "Start DocuGate"; Flags: nowait postinstall skipifsilent
