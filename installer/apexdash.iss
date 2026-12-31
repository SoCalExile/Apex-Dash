; Apex Dash - Windows installer (Inno Setup 6.3 or newer)
;
; Build:  python tools/build_installer.py      (see installer/README.md)
;   The build stages the app + a private Python into installer\staging and passes:
;   /DAppVersion=0.5.12-beta  /DStageDir=<staging folder>  /DOutputDir=<output folder>
;
; Per user, no admin prompt. Installs into %LOCALAPPDATA%\Programs\Apex Dash.
; Settings live next to the program and are never part of the install payload, so running a newer
; Setup.exe over an existing install keeps every personal file.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef StageDir
  #define StageDir "staging"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

#define AppName "Apex Dash"
#define AppExe "python\pythonw.exe"

[Setup]
AppId={{7D2B4C1E-5A8F-4E36-9B71-3C0A6E8D2F45}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Apex Dynamics
AppPublisherURL=https://github.com/SoCalExile/Apex-Dash
AppSupportURL=https://github.com/SoCalExile/Apex-Dash
AppUpdatesURL=https://github.com/SoCalExile/Apex-Dash/releases/latest
VersionInfoVersion={#SetupVersion}
VersionInfoDescription=Apex Dash Setup
DefaultDirName={localappdata}\Programs\{#AppName}
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableWelcomePage=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=Apex-Dash-Setup
SetupIconFile=..\apex.ico
UninstallDisplayIcon={app}\apex.ico
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
RestartApplications=no
SetupLogging=yes
UsePreviousAppDir=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
WelcomeLabel2=This will install [name/ver] on your computer.%n%nPython and everything else the Dash needs is included. No administrator password is needed.%n%nIf you already have Apex Dash, your settings are kept.
FinishedLabel=Apex Dash is installed. Open it any time from the "Apex Dash" shortcut on your desktop or in the Start menu.

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

; No [InstallDelete] for the bundled Python: deleting it first means a failed or cancelled upgrade
; (rollback) leaves the install without Python. Files are overwritten in place instead.

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\apex.ico"; Comment: "Apex Dynamics Flight Dash"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\apex.ico"; Comment: "Apex Dynamics Flight Dash"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; Description: "&Launch Apex Dash"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: files; Name: "{app}\apex-install.json"

[Code]
var
  ImportPage: TInputOptionWizardPage;
  ImportFolderPage: TInputDirWizardPage;
  OldFolder: String;
  WasUpgrade: Boolean;
  KeepSettings: Boolean;

function MarkerFile(): String;
begin
  Result := ExpandConstant('{app}\apex-install.json');
end;

function IsUpgradeInstall(): Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\unins000.exe')) or FileExists(MarkerFile());
end;

function BundledPython(Windowless: Boolean): String;
begin
  if Windowless then
    Result := ExpandConstant('{app}\python\pythonw.exe')
  else
    Result := ExpandConstant('{app}\python\python.exe');
end;

function ReadTextFile(const FileName: String; var Text: String): Boolean;
var
  Ansi: AnsiString;
begin
  Result := LoadStringFromFile(FileName, Ansi);
  Text := String(Ansi);
end;

function JsonString(const Text, Key: String): String;
var
  P, Q: Integer;
  Needle: String;
begin
  Result := '';
  Needle := '"' + Key + '"';
  P := Pos(Needle, Text);
  if P = 0 then Exit;
  P := P + Length(Needle);
  while (P <= Length(Text)) and (Text[P] <> '"') do P := P + 1;
  Inc(P);
  Q := P;
  while (Q <= Length(Text)) and (Text[Q] <> '"') do
  begin
    if Text[Q] = '\' then Inc(Q);
    Inc(Q);
  end;
  Result := Copy(Text, P, Q - P);
  StringChangeEx(Result, '\\', '\', True);
  StringChangeEx(Result, '\/', '/', True);
end;

{ Run the bundled Python helper and read its JSON result. }
function RunHelper(const Args: String; var Output: String): Boolean;
var
  Code: Integer;
  OutFile: String;
begin
  Result := False;
  Output := '';
  OutFile := ExpandConstant('{tmp}\apex-helper.json');
  DeleteFile(OutFile);
  if not FileExists(BundledPython(True)) then Exit;
  if Exec(BundledPython(True), Args + ' --out "' + OutFile + '"', ExpandConstant('{app}'),
          SW_HIDE, ewWaitUntilTerminated, Code) then
    Result := ReadTextFile(OutFile, Output);
end;

{ Close only this install's Dash before files are replaced. Never touches Star Citizen. }
procedure CloseRunningDash();
var
  Output: String;
begin
  if FileExists(ExpandConstant('{app}\apex_userdata.py')) then
    RunHelper('"' + ExpandConstant('{app}\apex_userdata.py') + '" close --root "' + ExpandConstant('{app}') + '"', Output);
end;

function FindOldFolder(): String;
var
  Output, Extra: String;
begin
  Result := '';
  Extra := ExpandConstant('{param:IMPORTFROM|}');
  if Extra <> '' then
  begin
    Result := Extra;
    Exit;
  end;
  if RunHelper('"' + ExpandConstant('{app}\apex_userdata.py') + '" find-old --dest "' + ExpandConstant('{app}') + '"', Output) then
    Result := JsonString(Output, 'path');
end;

procedure ImportFrom(const Folder: String);
var
  Output: String;
begin
  if (Folder = '') or not DirExists(Folder) then Exit;
  RunHelper('"' + ExpandConstant('{app}\apex_userdata.py') + '" import --from "' + Folder + '" --dest "' + ExpandConstant('{app}') + '"', Output);
  Log('Import settings from ' + Folder + ': ' + Output);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Output: String;
begin
  WasUpgrade := IsUpgradeInstall();
  CloseRunningDash();
  Result := '';
  if FileExists(ExpandConstant('{app}\apex_userdata.py')) then
  begin
    if RunHelper('"' + ExpandConstant('{app}\apex_userdata.py') + '" close --root "' + ExpandConstant('{app}') + '"', Output) then
      if Pos('"ok": false', Output) > 0 then
        Result := 'Apex Dash is still running and could not be closed. Close Apex Dash (QUIT DASH) and run Setup again.';
  end;
end;

procedure WriteMarker();
var
  Lines: TArrayOfString;
begin
  SetArrayLength(Lines, 1);
  Lines[0] := '{"kind": "installer", "version": "{#AppVersion}"}';
  SaveStringsToFile(MarkerFile(), Lines, False);
end;

procedure InitializeWizard();
begin
  ImportPage := CreateInputOptionPage(wpSelectTasks,
    'Bring your settings from an older Apex Dash?',
    'Only if you used the Dash before from a zip folder.',
    'If you used Apex Dash before from a zip folder, Setup can copy your settings (Betty, keybinds, layouts and so on) into the new install. Your old folder is not changed.',
    True, False);
  ImportPage.Add('Yes, copy my settings from:');
  ImportPage.Add('No, start fresh');
  ImportPage.SelectedValueIndex := 1;

  ImportFolderPage := CreateInputDirPage(ImportPage.ID,
    'Where is your old Apex Dash folder?',
    'Pick the folder that has your old settings.',
    'Select the old Apex-Dash folder (the one with start.bat in it), then click Next.',
    False, '');
  ImportFolderPage.Add('');
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if (PageID = ImportPage.ID) or (PageID = ImportFolderPage.ID) then
  begin
    if WizardSilent() or IsUpgradeInstall() then
      Result := True
    else if (PageID = ImportFolderPage.ID) and (ImportPage.SelectedValueIndex <> 0) then
      Result := True;
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = ImportPage.ID) and (OldFolder = '') then
  begin
    OldFolder := FindOldFolder();
    if OldFolder <> '' then
    begin
      ImportPage.CheckListBox.ItemCaption[0] := 'Yes, copy my settings from:  ' + OldFolder;
      ImportPage.SelectedValueIndex := 0;
      ImportFolderPage.Values[0] := OldFolder;
    end;
  end;
  if (CurPageID = ImportFolderPage.ID) and (ImportFolderPage.Values[0] = '') and (OldFolder <> '') then
    ImportFolderPage.Values[0] := OldFolder;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = ImportFolderPage.ID) and (ImportPage.SelectedValueIndex = 0) then
  begin
    if not DirExists(ImportFolderPage.Values[0]) then
    begin
      MsgBox('That folder was not found. Pick your old Apex-Dash folder, or click Back and choose "No, start fresh".', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

function ShouldRelaunch(): Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCHDASH|0}') = '1';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  From: String;
  Code: Integer;
begin
  if CurStep = ssDone then
  begin
    if WizardSilent() and ShouldRelaunch() then
      Exec(BundledPython(True), '"' + ExpandConstant('{app}\launcher.pyw') + '"', ExpandConstant('{app}'), SW_HIDE, ewNoWait, Code);
  end;
  if CurStep = ssPostInstall then
  begin
    WriteMarker();
    From := '';
    if not WasUpgrade then
    begin
      if WizardSilent() then
        From := ExpandConstant('{param:IMPORTFROM|}')
      else if ImportPage.SelectedValueIndex = 0 then
        From := ImportFolderPage.Values[0];
      if From <> '' then
        ImportFrom(From);
    end;
  end;
end;

{ ---- uninstall ---- }
function InitializeUninstall(): Boolean;
var
  Answer: Integer;
begin
  Result := True;
  KeepSettings := True;
  if not UninstallSilent() then
  begin
    Answer := MsgBox('Do you want to keep your Apex Dash settings (Betty, keybinds, layouts and so on)?' + #13#10 + #13#10 +
                     'Yes: keep them, so a later install gets them back.' + #13#10 +
                     'No: remove them too.' + #13#10 +
                     'Cancel: do not uninstall.', mbConfirmation, MB_YESNOCANCEL);
    if Answer = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
    KeepSettings := Answer = IDYES;
  end
  else
    KeepSettings := ExpandConstant('{param:REMOVESETTINGS|0}') <> '1';
  CloseRunningDash();
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Output: String;
  Code: Integer;
begin
  if (CurUninstallStep = usUninstall) and (not KeepSettings) then
  begin
    if FileExists(ExpandConstant('{app}\apex_userdata.py')) then
      Exec(BundledPython(True), '"' + ExpandConstant('{app}\apex_userdata.py') + '" remove-settings --root "' + ExpandConstant('{app}') + '"',
           ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code);
  end;
  if (CurUninstallStep = usPostUninstall) and KeepSettings then
  begin
    { leave settings; remove only the marker so a later zip install is not mistaken for an installer install }
    DeleteFile(MarkerFile());
  end;
end;
