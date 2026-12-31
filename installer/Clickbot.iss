#define MyAppName "Clickbot"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Clickbot"
#define MyAppExeName "Clickbot.exe"
#define MyAppId "{{8C9F1D72-6A44-4A83-9B19-3A6A8D42F5C1}}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\Clickbot
DefaultGroupName=Clickbot
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=Clickbot-Setup
Compression=lzma
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
Uninstallable=yes

[Files]
Source: "..\dist\Clickbot.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Clickbot"; Filename: "{app}\Clickbot.exe"
Name: "{autodesktop}\Clickbot"; Filename: "{app}\Clickbot.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Run]
Filename: "{app}\Clickbot.exe"; Description: "Launch Clickbot"; Flags: postinstall nowait skipifsilent

[Code]
const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppId}_is1';

function FindExistingUninstaller(var Uninstaller: String): Boolean;
begin
  Result := RegQueryStringValue(HKLM64, UninstallKey, 'UninstallString', Uninstaller);
  if not Result then
    Result := RegQueryStringValue(HKCU64, UninstallKey, 'UninstallString', Uninstaller);
end;

function RemoveExistingInstallation(const Uninstaller: String): Boolean;
var
  ExitCode: Integer;
begin
  Result := Exec(RemoveQuotes(Uninstaller),
    '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART',
    '', SW_SHOW, ewWaitUntilTerminated, ExitCode);
  if Result then
    Result := (ExitCode = 0);
end;

function InitializeSetup(): Boolean;
var
  Uninstaller: String;
  Choice: Integer;
begin
  Result := True;
  if FindExistingUninstaller(Uninstaller) then
  begin
    Choice := MsgBox(
      'Clickbot is already installed.' + #13#10 + #13#10 +
      'Yes: uninstall the existing files and reinstall Clickbot cleanly.' + #13#10 +
      'No: uninstall Clickbot and exit Setup.' + #13#10 +
      'Cancel: leave the current installation unchanged.',
      mbConfirmation, MB_YESNOCANCEL);
    if Choice = IDCANCEL then
      Result := False
    else if not RemoveExistingInstallation(Uninstaller) then
    begin
      MsgBox('The existing Clickbot installation could not be removed. Setup will stop.',
        mbError, MB_OK);
      Result := False;
    end
    else if Choice = IDNO then
      Result := False;
  end;
end;
