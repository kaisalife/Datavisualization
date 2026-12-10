; DataVisual 单体安装包（Inno Setup 6/7）
; 先运行 packaging\build_release.ps1 生成 dist\release\，再编译本脚本。
; 可用 build_release.ps1 -InstallDir/-DataDir 覆盖下面两个默认路径。

#define MyAppName "DataVisual"
#define MyAppVersion "0.1.0"
#define MyAppPublisher "DataVisual"
#define MyAppExeName "datavisual-winui.exe"

#ifndef MyDefaultInstallDir
  #define MyDefaultInstallDir "{localappdata}\Programs\DataVisual"
#endif
#ifndef MyDefaultDataDir
  #define MyDefaultDataDir "{localappdata}\DataVisualData"
#endif

[Setup]
AppId={{8D4A2B9E-4E42-4F3A-9B8E-1A0C5B7D6E21}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={#MyDefaultInstallDir}
DefaultGroupName={#MyAppName}
DisableDirPage=no
DisableProgramGroupPage=yes
OutputDir=..\..\dist\installer
OutputBaseFilename=DataVisual-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
UninstallDisplayIcon={app}\{#MyAppExeName}
CloseApplications=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："; Flags: unchecked

[Files]
Source: "..\..\dist\release\frontend\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\dist\release\launch\*"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\dist\release\backend\*"; DestDir: "{app}\backend"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\launch.vbs"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\launch.vbs"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\launch.vbs"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/IM {#MyAppExeName} /F"; Flags: runhidden; RunOnceId: "StopFrontend"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\backend"
Type: files; Name: "{app}\data-root.txt"
Type: filesandordirs; Name: "{app}\datavisual-winui.exe.WebView2"

[Registry]
Root: HKCU; Subkey: "Software\DataVisual"; ValueType: string; ValueName: "DataRoot"; ValueData: "{code:GetDataRootForRegistry}"; Flags: uninsdeletevalue

[Code]
var
  DataDirPage: TInputDirWizardPage;

function GetExistingDataDir(): String;
var
  Saved: String;
begin
  Result := '';
  // 不能用 {app}：InitializeWizard 阶段该常量还没有初始化。
  // 上一次安装的数据目录从 HKCU 读取，首次安装则回落到默认宏。
  if RegQueryStringValue(HKCU, 'Software\DataVisual', 'DataRoot', Saved) then
    Result := Trim(Saved);
end;

function GetDataRootForRegistry(Param: String): String;
begin
  if DataDirPage <> nil then
    Result := DataDirPage.Values[0]
  else
    Result := ExpandConstant('{#MyDefaultDataDir}');
end;

function GetDataDirFromCommandLine(): String;
var
  I: Integer;
  P: String;
begin
  Result := '';
  for I := 1 to ParamCount do
  begin
    P := ParamStr(I);
    if Pos('/DATA=', Uppercase(P)) = 1 then
    begin
      Result := Copy(P, 7, Length(P));
      Exit;
    end;
  end;
end;

procedure InitializeWizard();
var
  DefaultDataDir: String;
  CmdDataDir: String;
begin
  DataDirPage := CreateInputDirPage(
    wpSelectDir,
    '数据与缓存目录',
    '选择数据、图表和缓存保存的位置',
    'DataVisual 会把上传文件、图表、会话数据库和缓存保存到这里。建议选择空间充足的非系统盘。',
    False,
    ''
  );
  DataDirPage.Add('数据与缓存目录：');
  DefaultDataDir := GetExistingDataDir();
  if DefaultDataDir = '' then
    DefaultDataDir := ExpandConstant('{#MyDefaultDataDir}');
  CmdDataDir := GetDataDirFromCommandLine();
  if CmdDataDir <> '' then
    DefaultDataDir := CmdDataDir;
  DataDirPage.Values[0] := DefaultDataDir;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = DataDirPage.ID then
  begin
    if Trim(DataDirPage.Values[0]) = '' then
    begin
      MsgBox('请选择数据与缓存目录。', mbError, MB_OK);
      Result := False;
      exit;
    end;
    if not ForceDirectories(DataDirPage.Values[0]) then
    begin
      MsgBox('无法创建目录：' + DataDirPage.Values[0], mbError, MB_OK);
      Result := False;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    SaveStringToFile(ExpandConstant('{app}\data-root.txt'), DataDirPage.Values[0], False);
end;
