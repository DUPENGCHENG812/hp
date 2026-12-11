#ifndef AppVersion
  #error AppVersion is required
#endif
#ifndef VersionId
  #error VersionId is required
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
UninstallDisplayIcon={app}\Launcher.exe
AppMutex=ThermLab.Deployment.Session
SetupMutex=ThermLab.Deployment.Setup
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\dist\ThermLab\*"; DestDir: "{app}\app\versions\{#VersionId}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\dist\ThermLab\build.json"; DestDir: "{app}"; DestName: "factory.json"; Flags: ignoreversion
Source: "..\dist\Launcher.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\publisher.json"; DestDir: "{app}"; Flags: ignoreversion


[Icons]
Name: "{group}\ThermLab"; Filename: "{app}\Launcher.exe"
Name: "{userdesktop}\ThermLab"; Filename: "{app}\Launcher.exe"; Tasks: desktopicon

[UninstallDelete]
Type: files; Name: "{app}\app\current.json"
Type: files; Name: "{app}\app\request.json"
Type: dirifempty; Name: "{app}\app\versions"
Type: dirifempty; Name: "{app}\app"
