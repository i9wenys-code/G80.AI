#define AppName "80era AI Studio"
#define AppVersion "0.54.0"
#define AppPublisher "80era"
#define AppExeName "80era.exe"
#define PublishDir "..\artifacts\windows"

[Setup]
AppId={{A7F3C4D2-80EA-4B31-9D26-8031A0310001}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\80era
DefaultGroupName=80era AI Studio
DisableProgramGroupPage=yes
OutputDir=..\artifacts\installer
OutputBaseFilename=80era-Setup-{#AppVersion}-win-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=lowest
UninstallDisplayIcon={app}\{#AppExeName}
SetupLogging=yes
CloseApplications=yes
RestartApplications=no
VersionInfoVersion=0.54.0.0
VersionInfoProductName={#AppName}
VersionInfoCompany={#AppPublisher}

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加快捷方式："; Flags: unchecked

[Files]
Source: "{#PublishDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\80era AI Studio"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\80era AI Studio"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "启动 80era AI Studio"; Flags: postinstall nowait skipifsilent

[Code]
function IsWebView2Installed: Boolean;
var
  Version: String;
begin
  Result :=
    RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version) or
    RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version);
  if not Result then
    Result := RegKeyExists(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients');
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  if not IsWebView2Installed then
    MsgBox('未能确认 Microsoft Edge WebView2 Runtime 已安装。安装 80era 后如无法启动，请安装 Microsoft 官方 Evergreen WebView2 Runtime。', mbInformation, MB_OK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    MsgBox('80era 用户数据位于 %LOCALAPPDATA%\80era。为保护项目、剧本和媒体，本卸载程序不会删除该目录。', mbInformation, MB_OK);
end;
