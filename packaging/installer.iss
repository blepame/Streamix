; Установщик Streamix (Inno Setup 7). Сначала собрать программу: packaging\build.ps1
; FFmpeg не вкладывается, а скачивается при установке и проверяется по SHA-256.

#define AppName "Streamix"
#define AppVersion "0.1.0"
#define FFmpegVersion "9.1"
#define FFmpegArchive "ffmpeg-" + FFmpegVersion + "-essentials_build.7z"
#define FFmpegUrl "https://github.com/GyanD/codexffmpeg/releases/download/" + FFmpegVersion + "/" + FFmpegArchive
#define FFmpegSha256 "835b9a733445ba7a56a37a26cf7bde84e2f3ce7da2a8ec984276bb2abb1b922c"
#define FFmpegBytes "36671021"

[Setup]
AppId={{7B1E4C52-6A0F-4E5B-9C57-2D4F1A9E8B31}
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
UninstallDisplayIcon={app}\{#AppName}.exe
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
Source: "..\dist\{#AppName}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#FFmpegUrl}"; DestDir: "{app}\ffmpeg"; DestName: "{#FFmpegArchive}"; \
    ExternalSize: {#FFmpegBytes}; Hash: "{#FFmpegSha256}"; Excludes: "ffplay.exe"; \
    Flags: external download extractarchive recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; AppUserModelID: "Streamix.App"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppName}.exe"; AppUserModelID: "Streamix.App"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppName}.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

; Настройки, отметки и клипы лежат вне папки установки и при удалении не стираются.
