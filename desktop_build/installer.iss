; Windows installer for ytauto Studio (Inno Setup 6). Built by desktop_build/build.py:
;   ISCC /DAppVersion=1.0.0 /DSourceDir=<dist\app\ytauto Studio> /DOutDir=<dist> /DIconFile=<app_icon.ico> installer.iss
; Installs for the current user only (no admin needed). Settings, API keys, YouTube logins and videos
; live in %LOCALAPPDATA%\ytauto Studio and are kept on uninstall / update.

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6F1C2B7E-8D4A-4E59-9C3B-2A7D5E1F0B64}
AppName=ytauto Studio
AppVersion={#AppVersion}
AppPublisher=ytauto
DefaultDirName={localappdata}\Programs\ytauto Studio
DefaultGroupName=ytauto Studio
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutDir}
OutputBaseFilename=ytauto-Studio-{#AppVersion}-windows-setup
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\ytauto Studio.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start ytauto Studio when I sign in to Windows (in the tray, so the daily schedule runs)"; GroupDescription: "Schedule:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\ytauto Studio"; Filename: "{app}\ytauto Studio.exe"
Name: "{autodesktop}\ytauto Studio"; Filename: "{app}\ytauto Studio.exe"; Tasks: desktopicon
Name: "{userstartup}\ytauto Studio"; Filename: "{app}\ytauto Studio.exe"; Parameters: "--hidden"; Tasks: autostart

[Run]
Filename: "{app}\ytauto Studio.exe"; Description: "Open ytauto Studio now"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
