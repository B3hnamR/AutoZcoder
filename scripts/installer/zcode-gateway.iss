; Zcode Gateway - Windows installer (Inno Setup 6.3+ / 7.x)
;
; Build with scripts\installer\build_installer.ps1, which builds the exe
; first and passes /DMyAppVersion. Compiling this file on its own works too
; as long as .local\dist\ZcodeGateway.exe already exists.
;
; Design notes:
;   * admin install by default (Program Files); the mode dialog lets a user
;     pick a per-user install instead (no UAC).
;   * the app's own installed.flag next to the exe tells the gateway to keep
;     config/accounts/logs in %LOCALAPPDATA%\ZcodeGateway, so uninstalling
;     never touches user data.
;   * AppMutex matches gui_main.MUTEX_NAME so Setup can close a running copy.

#ifndef MyAppVersion
  #define MyAppVersion "3.1.0"
#endif

#define MyAppName "Zcode Gateway"
#define MyAppPublisher "B3hnamR"
#define MyAppURL "https://github.com/B3hnamR/AutoZcoder"
#define MyAppExeName "ZcodeGateway.exe"
#define RepoRoot AddBackslash(SourcePath) + "..\.."

[Setup]
AppId={{982950A2-06F2-4F6A-B440-B34F9DEEB7D4}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
VersionInfoVersion={#MyAppVersion}.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} Setup
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
DefaultDirName={autopf}\{#MyAppName}
DisableProgramGroupPage=yes
DisableWelcomePage=no
LicenseFile={#RepoRoot}\LICENSE
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog commandline
OutputDir={#RepoRoot}\.local\dist
OutputBaseFilename=ZcodeGateway-Setup-{#MyAppVersion}
SetupIconFile={#RepoRoot}\assets\zcode.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
WizardStyle=modern
WizardImageFile={#RepoRoot}\scripts\installer\assets\wizard-large.bmp
WizardSmallImageFile={#RepoRoot}\scripts\installer\assets\wizard-small.bmp
WizardImageStretch=no
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
AppMutex=ZcodeGatewayByB3hnamR-SingleInstance
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
ShowLanguageDialog=no
AllowNoIcons=yes
DefaultGroupName={#MyAppName}

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"
Name: "autostart"; Description: "Start Zcode Gateway when I &sign in"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "{#RepoRoot}\.local\dist\ZcodeGateway.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#RepoRoot}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
; Tells zcode_gateway.paths.base_dir() to keep user data in
; %LOCALAPPDATA%\ZcodeGateway instead of the program folder.
Source: "installed.flag"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKA; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "ZcodeGateway"; ValueData: """{app}\{#MyAppExeName}"""; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent runasoriginaluser