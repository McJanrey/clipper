; Inno Setup script for Clipper.
; Packages the PyInstaller onedir output (dist\Clipper) into Clipper-Setup.exe.
; Build: iscc installer.iss   (run build.ps1 to do everything)

#define MyApp "Clipper"
#ifndef MyVer
#define MyVer "1.9.1"
#endif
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
; updates: close the running app, reuse the existing install dir (same AppId), never touch %LOCALAPPDATA%\Clipper (runtime, clips, settings)
CloseApplications=yes
RestartApplications=no
UsePreviousAppDir=yes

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
; an in-app update runs silent: open Clipper again by itself (/NOLAUNCH for build tests)
Filename: "{app}\{#MyExe}"; Flags: nowait runasoriginaluser; Check: WizardSilent and not NoLaunch

[Code]
function NoLaunch: Boolean;
begin
  Result := Pos('/NOLAUNCH', UpperCase(GetCmdTail)) > 0;
end;
