; Inno Setup script for Clipper.
; Packages the PyInstaller onedir output (dist\Clipper) into Clipper-Setup.exe.
; Build: iscc installer.iss   (run build.ps1 to do everything)

#define MyApp "Clipper"
#define MyVer "1.3.0"
#define MyPublisher "McJanrey"
#define MyExe "Clipper.exe"

[Setup]
AppId={{B5E3B4A0-9C2E-4E2A-9F1B-CL1PPER000001}
AppName={#MyApp}
AppVersion={#MyVer}
AppPublisher={#MyPublisher}
DefaultDirName={autopf}\{#MyApp}
DefaultGroupName={#MyApp}
DisableProgramGroupPage=yes
OutputDir=installer_out
OutputBaseFilename=Clipper-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#if FileExists("assets\clipper.ico")
SetupIconFile=assets\clipper.ico
#endif
UninstallDisplayIcon={app}\{#MyExe}
PrivilegesRequired=lowest

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"

[Files]
Source: "dist\Clipper\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyApp}"; Filename: "{app}\{#MyExe}"
Name: "{group}\Uninstall {#MyApp}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyApp}"; Filename: "{app}\{#MyExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyExe}"; Description: "Launch {#MyApp}"; Flags: nowait postinstall skipifsilent
