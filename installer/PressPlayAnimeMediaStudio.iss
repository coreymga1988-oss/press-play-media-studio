#ifndef AppVersion
  #define AppVersion "0.7.12"
#endif

#define MyAppName "PressPlayAnime Media Studio"
#define MyAppExeName "PressPlayAnimeMediaStudio.exe"
#define WebView2BootstrapperName "MicrosoftEdgeWebview2Setup.exe"

[Setup]
AppId={{7D08E647-8C2A-4BE6-A21C-C7CCBBF9D7A1}
AppName={#MyAppName}
AppVersion={#AppVersion}
AppVerName={#MyAppName} {#AppVersion}
AppPublisher=PressPlayAnime
DefaultDirName={localappdata}\Programs\PressPlayAnime Media Studio
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=PressPlayAnimeMediaStudio-Setup-v{#AppVersion}
SetupIconFile=..\assets\logo.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
CloseApplicationsFilter=PressPlayAnimeMediaStudio.exe
RestartApplications=no
SetupLogging=yes
VersionInfoCompany=PressPlayAnime
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#AppVersion}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Dirs]
; The app stores its private Python runtime, downloaded tools and user settings
; next to the EXE. Preserve that data folder when the app itself is uninstalled.
Name: "{app}\PressPlayAnimeMediaStudio_Data"; Flags: uninsneveruninstall

[Files]
; List the temporary bootstrapper first because SolidCompression is enabled.
; It is compiled into Setup but extracted only if WebView2 is missing.
Source: "resources\{#WebView2BootstrapperName}"; Flags: dontcopy noencryption
; The Go launcher embeds the PyInstaller WebView host and application payload.
; Keep this exact EXE as a separate GitHub Release asset too: the in-app updater
; downloads PressPlayAnimeMediaStudio.exe directly and verifies its SHA-256.
Source: "..\PressPlayAnimeMediaStudio.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\PressPlayAnime-Media-Studio-Windows-README.txt"; DestDir: "{app}\Documentation"; Flags: ignoreversion
Source: "..\THIRD-PARTY-NOTICES.txt"; DestDir: "{app}\Documentation"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: postinstall nowait skipifsilent

[Code]
const
  WebView2ClientGuid = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function IsUsableRuntimeVersion(const Version: String): Boolean;
begin
  Result := (Trim(Version) <> '') and (Trim(Version) <> '0.0.0.0');
end;

function IsWebView2RuntimeInstalled: Boolean;
var
  RuntimeVersion: String;
begin
  Result := RegQueryStringValue(
    HKLM64,
    'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\' + WebView2ClientGuid,
    'pv', RuntimeVersion);
  if Result then
    Result := IsUsableRuntimeVersion(RuntimeVersion);

  if not Result then
  begin
    RuntimeVersion := '';
    Result := RegQueryStringValue(
      HKCU,
      'Software\Microsoft\EdgeUpdate\Clients\' + WebView2ClientGuid,
      'pv', RuntimeVersion);
    if Result then
      Result := IsUsableRuntimeVersion(RuntimeVersion);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  BootstrapperPath: String;
begin
  if (CurStep = ssPostInstall) and not IsWebView2RuntimeInstalled then
  begin
    Log('WebView2 Evergreen Runtime was not detected; running the bundled Microsoft bootstrapper.');
    try
      ExtractTemporaryFile('{#WebView2BootstrapperName}');
      BootstrapperPath := ExpandConstant('{tmp}\{#WebView2BootstrapperName}');
      if Exec(BootstrapperPath, '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
      begin
        if (ResultCode = 0) or (ResultCode = 3010) then
          Log('WebView2 bootstrapper completed successfully (or requested a reboot).')
        else
          MsgBox(
            'PressPlayAnime Media Studio was installed, but the WebView2 Runtime installer returned exit code ' + IntToStr(ResultCode) + '.' + #13#10#13#10 +
            'The app needs Microsoft Edge WebView2 Runtime. You can install it from https://developer.microsoft.com/microsoft-edge/webview2/.',
            mbInformation, MB_OK);
      end
      else
        MsgBox(
          'PressPlayAnime Media Studio was installed, but the WebView2 Runtime installer could not be started.' + #13#10#13#10 +
          'The app needs Microsoft Edge WebView2 Runtime. You can install it from https://developer.microsoft.com/microsoft-edge/webview2/.',
          mbInformation, MB_OK);
    except
      MsgBox(
        'PressPlayAnime Media Studio was installed, but the WebView2 Runtime could not be installed automatically.' + #13#10#13#10 +
        'The app needs Microsoft Edge WebView2 Runtime. You can install it from https://developer.microsoft.com/microsoft-edge/webview2/.',
        mbInformation, MB_OK);
    end;
  end
  else if CurStep = ssPostInstall then
    Log('WebView2 Runtime is already installed; skipping its bootstrapper.');
end;
