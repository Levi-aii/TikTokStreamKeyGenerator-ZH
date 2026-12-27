; Inno Setup installer script for 通道直播 (Windows Desktop Application)
#ifndef AppVersion
  #define AppVersion "3.5.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\build\Launcher.dist"
#endif
#ifndef OutputDir
  #define OutputDir "..\artifacts"
#endif

[Setup]
AppId={{8F6E2C4D-9B3A-4E71-A210-5C8D9E4F1B30}
AppName=通道直播
AppVersion={#AppVersion}
AppVerName=通道直播 v{#AppVersion}
AppPublisher=通道直播工作台
DefaultDirName={localappdata}\Programs\TongdaoLive
DefaultGroupName=通道直播
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename=TongdaoLive-Setup-{#AppVersion}
SetupIconFile=..\assets\app-icon.ico
UninstallDisplayIcon={app}\TiktokStreamKeyGenerator.exe
UninstallDisplayName=通道直播
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建「通道直播」桌面快捷方式"; GroupDescription: "桌面与开始菜单快捷方式:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\通道直播"; Filename: "{app}\TiktokStreamKeyGenerator.exe"; IconFilename: "{app}\assets\app-icon.ico"; Comment: "通道直播 - 多账号独立通道直播工作台"
Name: "{autodesktop}\通道直播"; Filename: "{app}\TiktokStreamKeyGenerator.exe"; IconFilename: "{app}\assets\app-icon.ico"; Comment: "通道直播 - 多账号独立通道直播工作台"; Tasks: desktopicon
Name: "{autoprograms}\卸载通道直播"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\TiktokStreamKeyGenerator.exe"; Description: "立即启动 通道直播"; Flags: nowait postinstall skipifsilent
