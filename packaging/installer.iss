; Установщик Streamix (Inno Setup 7). Сначала собрать программу: packaging\build.ps1
; FFmpeg не вкладывается, а скачивается при установке и проверяется по SHA-256.

; AppName, AppId и AppVersion можно задать через /D: так проверяется обновление на пробной
; установке, не затрагивая настоящую.
#ifndef AppName
  #define AppName "Streamix"
#endif
#ifndef AppId
  #define AppId "{{7B1E4C52-6A0F-4E5B-9C57-2D4F1A9E8B31}"
#endif
#ifndef AppVersion
  #define AppVersion "0.5.5"
#endif
#define Product "Streamix"
#define ProductExe "Streamix.exe"
#define FFmpegVersion "9.1"
#define FFmpegArchive "ffmpeg-" + FFmpegVersion + "-essentials_build.7z"
#define FFmpegUrl "https://github.com/GyanD/codexffmpeg/releases/download/" + FFmpegVersion + "/" + FFmpegArchive
#define FFmpegSha256 "835b9a733445ba7a56a37a26cf7bde84e2f3ce7da2a8ec984276bb2abb1b922c"
#define FFmpegBytes "36671021"

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppName}
AppPublisherURL=https://github.com/blepame/Streamix
DefaultDirName={autopf}\{#AppName}
DisableDirPage=no
DisableProgramGroupPage=yes
; Ставится в профиль пользователя, права администратора не нужны.
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=StreamixSetup
SetupIconFile=..\streamix\assets\icon.ico
UninstallDisplayIcon={app}\{#ProductExe}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchiveExtraction=full
CloseApplications=yes

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\{#Product}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#FFmpegUrl}"; DestDir: "{app}\ffmpeg"; DestName: "{#FFmpegArchive}"; \
    ExternalSize: {#FFmpegBytes}; Hash: "{#FFmpegSha256}"; Excludes: "ffplay.exe"; \
    Flags: external download extractarchive recursesubdirs createallsubdirs ignoreversion; \
    Check: NeedFFmpeg

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#ProductExe}"; AppUserModelID: "Streamix.App"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#ProductExe}"; AppUserModelID: "Streamix.App"; Tasks: desktopicon

[Run]
Filename: "{app}\{#ProductExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
; Обновление из самой программы идёт без окон мастера: после него программа открывается снова.
Filename: "{app}\{#ProductExe}"; Flags: nowait; Check: IsUpdate

; Настройки, отметки и клипы лежат вне папки установки и при удалении не стираются.

[Code]
function IsUpdate: Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/UPDATE') = 0 then
      Result := True;
end;

{ Та же версия FFmpeg уже распакована: заново не скачиваем. }
function NeedFFmpeg: Boolean;
var
  Bin: String;
begin
  Bin := ExpandConstant('{app}\ffmpeg\ffmpeg-{#FFmpegVersion}-essentials_build\bin\');
  Result := not (FileExists(Bin + 'ffmpeg.exe') and FileExists(Bin + 'ffprobe.exe'));
end;

{ При обновлении программа ещё закрывается: ждём, пока освободит свои файлы. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Waited: Integer;
begin
  Result := '';
  if not IsUpdate then
    exit;
  Waited := 0;
  while CheckForMutexes('StreamixRunning') and (Waited < 240) do
  begin
    Sleep(500);
    Waited := Waited + 1;
  end;
  if CheckForMutexes('StreamixRunning') then
    Result := 'Streamix не закрылся. Закройте его и повторите обновление.';
end;
