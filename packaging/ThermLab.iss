#ifndef AppVersion
  #error AppVersion is required
#endif

[Setup]
AppId={{D8EA0497-02FB-4F04-A2C3-227E393C6287}
AppName=ThermLab
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\ThermLab
DefaultGroupName=ThermLab
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=ThermoLab_Setup_v{#AppVersion}_x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\ThermLab.exe
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\dist\ThermLab\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\ThermLab"; Filename: "{app}\ThermLab.exe"
Name: "{userdesktop}\ThermLab"; Filename: "{app}\ThermLab.exe"; Tasks: desktopicon
