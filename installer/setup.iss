; Installer for ordinary users. No administrator rights are needed.
; Built by .github/workflows/build.yml:  ISCC /DAppVersion=1.0 installer\setup.iss

#ifndef AppVersion
  #error Give the version with /DAppVersion
#endif

[Setup]
AppId={{8E3B5C1F-6A0D-4E57-9B64-2D1F7C5A9E30}
AppName=Local PC Assistant
AppVersion={#AppVersion}
AppPublisher=Yusuf Adnan
DefaultDirName={code:DefaultFolder}
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; The program holds this while it runs, so its files are never replaced under it.
AppMutex=Local\LocalPCAssistant
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\LocalPCAssistant.exe
OutputDir=..\dist
OutputBaseFilename=LocalPCAssistant-{#AppVersion}-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Messages]
SelectDirBrowseLabel=The app also keeps its settings and history in this folder. To continue, click Next. To choose another folder, click Browse.

[Tasks]
Name: desktopicon; Description: "Create a &desktop shortcut"; Flags: unchecked

[Files]
Source: "..\dist\LocalPCAssistant\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Local PC Assistant"; Filename: "{app}\LocalPCAssistant.exe"
Name: "{autodesktop}\Local PC Assistant"; Filename: "{app}\LocalPCAssistant.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\LocalPCAssistant.exe"; Description: "Start Local PC Assistant"; Flags: nowait postinstall skipifsilent

[Code]
const
  FixedDrive = 3;

function GetDriveType(Root: String): Cardinal;
external 'GetDriveTypeW@kernel32.dll stdcall';

{ A second hard disk if there is one, so that a full Windows drive is spared. }
function DefaultFolder(Param: String): String;
var
  I: Integer;
  Letter: String;
  Free, Total, Most: Int64;
begin
  Result := ExpandConstant('{localappdata}\Programs\LocalPCAssistant');
  Most := 1024 * 1024 * 1024;
  for I := Ord('C') to Ord('Z') do
  begin
    Letter := Chr(I) + ':';
    if (CompareText(Letter, ExpandConstant('{sd}')) <> 0)
      and (GetDriveType(Letter + '\') = FixedDrive)
      and GetSpaceOnDisk64(Letter + '\', Free, Total) and (Free > Most) then
    begin
      Most := Free;
      Result := Letter + '\LocalPCAssistant';
    end;
  end;
end;

{ Removes only files with the app's own names. The folder could hold other things. }
procedure DeleteOwnData;
var
  App: String;
begin
  App := ExpandConstant('{app}');
  DeleteFile(App + '\config\settings.json');
  DeleteFile(App + '\data\assistant.db');
  DeleteFile(App + '\data\assistant.db-journal');
  DeleteFile(App + '\logs\app.log');
  DeleteFile(App + '\logs\app.log.1');
  DeleteFile(App + '\logs\app.log.2');
  DeleteFile(App + '\logs\app.log.3');
  { These succeed only for empty folders, so saved reports stay. }
  RemoveDir(App + '\config');
  RemoveDir(App + '\logs');
  RemoveDir(App + '\data\tmp');
  RemoveDir(App + '\data\reports');
  RemoveDir(App + '\data');
  RemoveDir(App);
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if (Step = usPostUninstall) and not UninstallSilent then
    if MsgBox('Also delete the app''s settings and history?' + #13#10 + #13#10
        + 'Reports you saved and your own files are not touched.',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DeleteOwnData;
end;
