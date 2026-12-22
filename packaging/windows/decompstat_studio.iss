; Inno Setup 6 Script for DecompStat Studio (Standalone Windows x64, Zero Admin, 100% Offline)
#ifndef AppVersion
  #define AppVersion "0.3.0rc10"
#endif
#ifndef StageDir
  #define StageDir "stage"
#endif
#ifndef OutputDir
  #define OutputDir "dist_installer"
#endif

[Setup]
AppId={{8D6B4F7A-9C21-4E53-A1E2-7C8F904D2B19}
AppName=DecompStat Studio
AppVersion={#AppVersion}
AppVerName=DecompStat Studio {#AppVersion}
AppPublisher=Yevgen Yurenko (Palacky University Olomouc)
AppPublisherURL=https://github.com/yevgenyurenko/decompstat-studio
AppSupportURL=https://github.com/yevgenyurenko/decompstat-studio
AppUpdatesURL=https://github.com/yevgenyurenko/decompstat-studio
DefaultDirName={localappdata}\DecompStat Studio
DefaultGroupName=DecompStat Studio
AllowNoIcons=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile={#StageDir}\LICENSE
InfoBeforeFile={#StageDir}\INSTALLER_NOTICE.txt
OutputDir={#OutputDir}
OutputBaseFilename=DecompStat_Studio_Setup
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=no
UninstallDisplayName=DecompStat Studio {#AppVersion}
UninstallDisplayIcon={app}\python\python.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &Desktop shortcut for DecompStat Studio"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\DecompStat Studio"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\Launch_DecompStat_Studio.vbs"""; WorkingDir: "{app}"; IconFilename: "{app}\python\python.exe"; Comment: "Launch DecompStat Studio (127.0.0.1:5071, 100% offline)"
Name: "{group}\Stop DecompStat Studio"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\Stop_DecompStat_Studio.vbs"""; WorkingDir: "{app}"; IconFilename: "{sys}\shell32.dll"; IconIndex: 27; Comment: "Stop DecompStat Studio cleanly"
Name: "{group}\DecompStat Studio User Guide"; Filename: "{app}\docs\USER_GUIDE.md"; WorkingDir: "{app}"
Name: "{group}\Uninstall DecompStat Studio"; Filename: "{uninstallexe}"
Name: "{userdesktop}\DecompStat Studio"; Filename: "{sys}\wscript.exe"; Parameters: """{app}\Launch_DecompStat_Studio.vbs"""; WorkingDir: "{app}"; IconFilename: "{app}\python\python.exe"; Comment: "Launch DecompStat Studio (127.0.0.1:5071, 100% offline)"; Tasks: desktopicon

[Run]
Filename: "{sys}\wscript.exe"; Parameters: """{app}\Launch_DecompStat_Studio.vbs"""; WorkingDir: "{app}"; Description: "Launch DecompStat Studio now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\python\python.exe"; Parameters: "-m decompstat_studio.cli stop --port 5071"; WorkingDir: "{app}"; Flags: runhidden; RunOnceId: "StopDecompStatStudioBeforeUninstall"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: dirifempty; Name: "{app}"
