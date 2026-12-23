[Setup]
AppId={{39E547C5-189F-47E5-AC56-0881E132A87D}
AppName=Aruba Wireless Quality Monitor
AppVersion={#ProductVersion}
AppPublisher=Aruba Wireless Quality Monitor contributors
AppPublisherURL=https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor
DefaultDirName={code:ProgramDirectory}
ShowLanguageDialog=no
LanguageDetectionMethod=uilanguage
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableFinishedPage=yes
UsePreviousAppDir=no
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.22000
OutputBaseFilename=AWQM-Setup
SetupIconFile={#AppIcon}
Compression=lzma2
SolidCompression=yes
CloseApplications=no
RestartApplications=no
Uninstallable=not StageUpgrade
UninstallFilesDir={autopf}\AWQM Setup\Uninstall
UninstallDisplayIcon={app}\AWQM.exe
WizardStyle=modern
VersionInfoVersion={#ProductVersion}.0

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Administrators use the existing authenticated offline upgrade and rollback procedure.
Source: "{#ServiceArchive}"; DestDir: "{commonpf}\AWQM Setup\Packages\{#ProductVersion}"; Check: IsAdminInstallMode; Flags: ignoreversion
Source: "{#ServiceManifest}"; DestDir: "{commonpf}\AWQM Setup\Packages\{#ProductVersion}"; Check: IsAdminInstallMode; Flags: ignoreversion

[InstallDelete]
; Remove known retired files shipped by earlier in-place installations.
Type: files; Name: "{app}\_internal\awqm\static\index.html"; Check: not StageUpgrade
Type: files; Name: "{app}\_internal\awqm\static\app.js"; Check: not StageUpgrade
Type: files; Name: "{app}\capacity-result.json"; Check: not StageUpgrade
Type: files; Name: "{app}\https-result.json"; Check: not StageUpgrade
Type: files; Name: "{app}\retained-result.json"; Check: not StageUpgrade
Type: files; Name: "{app}\lifecycle-result.json"; Check: not StageUpgrade
Type: files; Name: "{app}\ssh-validation-result.json"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\ENGINE_DEMO.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\SECURITY_PREVIEW.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\CI_WORKFLOW.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\DEPENDENCY_AUDIT.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\DESIGN.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\ENGINE.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\FOLLOWUP_ACCEPTANCE.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\FOLLOWUP_DEVELOPMENT_REPORT_KO.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\HISTORY.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\PROGRESS.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\REMAINING_DEVELOPMENT_REPORT_KO.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\STATUS.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\V1_REQUIREMENTS_TRACKER.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\VALIDATION.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\superpowers\plans\2026-11-25-device-settings.md"; Check: not StageUpgrade
Type: files; Name: "{app}\docs\superpowers\specs\2026-11-25-device-settings-design.md"; Check: not StageUpgrade

[Icons]
Name: "{autoprograms}\Aruba Wireless Quality Monitor"; Filename: "{app}\AWQM.exe"; WorkingDir: "{app}"; Check: not StageUpgrade
Name: "{autodesktop}\Aruba Wireless Quality Monitor"; Filename: "{app}\AWQM.exe"; WorkingDir: "{app}"; IconFilename: "{app}\_internal\awqm\assets\app.ico"; Check: not StageUpgrade

[Run]
Filename: "{app}\AWQM.exe"; WorkingDir: "{app}"; Flags: nowait skipifsilent runasoriginaluser; Check: CanOpenDashboard

[Code]
var
  PreparingUpgrade: Boolean;

function StageUpgrade: Boolean;
begin
  Result := PreparingUpgrade;
end;

function CanOpenDashboard: Boolean;
begin
  Result := not StageUpgrade and not IsAdmin;
end;

function InitializeSetup: Boolean;
begin
  PreparingUpgrade := IsAdminInstallMode and
    (RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\AWQM') or
     FileExists(ExpandConstant('{commonpf}\AWQM\AWQM.exe')));
  Result := True;
end;

function ProgramDirectory(Param: String): String;
begin
  if StageUpgrade then
    Result := ExpandConstant('{commonpf}\AWQM Setup\Candidates\{#ProductVersion}')
  else
    Result := ExpandConstant('{autopf}\AWQM');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if IsAdminInstallMode and (CompareText(ExpandConstant('{app}'), ProgramDirectory('')) <> 0) then
    Result := 'Service installation requires the designated Program Files directory.'
  { The launcher already requested a clean exit. Catch a restart during setup startup. }
  else if (not IsAdminInstallMode) and (CompareText(ExpandConstant('{app}'), ProgramDirectory('')) = 0)
          and (FindWindowByClassName('AWQM.Desktop') <> 0) then
    Result := 'AWQM이 실행 중입니다. 트레이에서 AWQM 종료를 선택한 뒤 업데이트를 다시 실행하세요.';
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  { Interactive Inno Setup keeps a Ready page when every earlier page is hidden. }
  if (CurPageID = wpReady) and not WizardSilent and not IsAdminInstallMode then
    PostMessage(WizardForm.NextButton.Handle, $00F5, 0, 0);  { BM_CLICK }
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssDone) and StageUpgrade and not WizardSilent then
    MsgBox('기존 설치를 확인하여 새 버전을 별도 폴더에 준비했습니다.' + #13#10 +
      ExpandConstant('{app}') + #13#10 +
      '서비스 관리자의 오프라인 업데이트 절차로 전환할 수 있습니다.',
      mbInformation, MB_OK);
end;

function ConfirmProgramOnlyUninstall: Boolean;
var
  Choice: TSetupForm;
  ScopeText, HoldText: TNewStaticText;
  ModeA, ModeB, ModeC: TNewRadioButton;
  ContinueButton, CancelButton: TNewButton;
  ScopeLabel: String;
begin
  Result := False;
  Choice := CreateCustomForm(440, 245, False, False);
  try
    Choice.Caption := '어디까지 제거할까요?';
    Choice.Position := poScreenCenter;
    if IsAdminInstallMode then ScopeLabel := '서비스 설치 범위'
    else ScopeLabel := '현재 사용자 설치 범위';

    ScopeText := TNewStaticText.Create(Choice);
    ScopeText.Parent := Choice;
    ScopeText.SetBounds(ScaleX(16), ScaleY(14), Choice.ClientWidth - ScaleX(32), ScaleY(45));
    ScopeText.AutoSize := False;
    ScopeText.WordWrap := True;
    ScopeText.Caption := ScopeLabel + #13#10 + '프로그램 폴더: ' + ExpandConstant('{app}');

    ModeA := TNewRadioButton.Create(Choice);
    ModeA.Parent := Choice;
    ModeA.SetBounds(ScaleX(16), ScaleY(66), Choice.ClientWidth - ScaleX(32), ScaleY(22));
    ModeA.Caption := 'A. 프로그램만 제거 (장비, 설정 및 수집 이력 보존)';
    ModeA.Checked := True;

    ModeB := TNewRadioButton.Create(Choice);
    ModeB.Parent := Choice;
    ModeB.SetBounds(ScaleX(16), ScaleY(93), Choice.ClientWidth - ScaleX(32), ScaleY(22));
    ModeB.Caption := 'B. 수집 이력 삭제 후 제거 (현재 사용할 수 없음)';
    ModeB.Enabled := False;

    ModeC := TNewRadioButton.Create(Choice);
    ModeC.Parent := Choice;
    ModeC.SetBounds(ScaleX(16), ScaleY(120), Choice.ClientWidth - ScaleX(32), ScaleY(22));
    ModeC.Caption := 'C. 모든 데이터 삭제 후 제거 (현재 사용할 수 없음)';
    ModeC.Enabled := False;

    HoldText := TNewStaticText.Create(Choice);
    HoldText.Parent := Choice;
    HoldText.SetBounds(ScaleX(16), ScaleY(153), Choice.ClientWidth - ScaleX(32), ScaleY(38));
    HoldText.AutoSize := False;
    HoldText.WordWrap := True;
    HoldText.Caption := '서비스·관리자 설치에서는 데이터 삭제형 제거를 사용할 수 없습니다.';

    ContinueButton := TNewButton.Create(Choice);
    ContinueButton.Parent := Choice;
    ContinueButton.SetBounds(Choice.ClientWidth - ScaleX(219), Choice.ClientHeight - ScaleY(44), ScaleX(112), ScaleY(27));
    ContinueButton.Caption := '프로그램만 제거';
    ContinueButton.ModalResult := mrOk;

    CancelButton := TNewButton.Create(Choice);
    CancelButton.Parent := Choice;
    CancelButton.SetBounds(Choice.ClientWidth - ScaleX(98), Choice.ClientHeight - ScaleY(44), ScaleX(82), ScaleY(27));
    CancelButton.Caption := '취소';
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;
    CancelButton.Default := True;
    Choice.ActiveControl := CancelButton;
    Result := (Choice.ShowModal = mrOk) and ModeA.Checked and not ModeB.Checked and not ModeC.Checked;
  finally
    Choice.Free;
  end;
end;

function ServiceRegistrationAbsent: Boolean;
var
  ScmCode: Integer;
begin
  { Both the exact machine registry and SCM must confirm absence. A failed
    query, pending registration deletion or inaccessible service blocks. }
  Result := False;
  if RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\AWQM') then Exit;
  ScmCode := 0;
  if Exec(ExpandConstant('{sys}\sc.exe'), 'query "AWQM"', '', SW_HIDE,
      ewWaitUntilTerminated, ScmCode) then
    Result := ScmCode = 1060;
end;

function ServiceRecoveryMarkerPresent: Boolean;
var
  Marker: String;
begin
  Marker := ExpandConstant('{commonappdata}\AWQM\.awqm-reset-pending.json');
  Result := FileExists(Marker) or DirExists(Marker);
end;

function InitializeUninstall: Boolean;
begin
  Result := True;
  if IsAdminInstallMode or
      (CompareText(ExpandConstant('{app}'), ExpandConstant('{commonpf}\AWQM')) = 0) then
    Result := IsAdminInstallMode and
      (CompareText(ExpandConstant('{app}'), ExpandConstant('{commonpf}\AWQM')) = 0) and
      ServiceRegistrationAbsent;
  if not Result then begin
    if not UninstallSilent then
      MsgBox('서비스를 정상 중지하고 등록 해제한 후 프로그램을 제거하세요.', mbInformation, MB_OK);
    Exit;
  end;
  { No data operation or separate choice occurs before Inno's startup confirmation. }
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  RunKey, Saved: String;
  ReviewCode: Integer;
  ReviewArgument: String;
begin
  { Run the native selector only at the documented pre-uninstall step,
    after the ordinary uninstall startup confirmation. The same helper
    keeps live transport custody through selection and data confirmation.
    Abort before program removal on every result except verified A/B/C. }
  if (CurUninstallStep = usUninstall) and IsAdminInstallMode and not ServiceRegistrationAbsent then
    Abort;
  if (CurUninstallStep = usUninstall) and IsAdminInstallMode and
      UninstallSilent and ServiceRecoveryMarkerPresent then Abort;
  if (CurUninstallStep = usUninstall) and (not UninstallSilent) then begin
    ReviewCode := 12;
    if IsAdminInstallMode then ReviewArgument := '--internal-service-uninstall-review'
    else ReviewArgument := '--internal-uninstall-review';
    if not Exec(ExpandConstant('{app}\AWQM.exe'), ReviewArgument,
        ExpandConstant('{app}'), SW_SHOWNORMAL, ewWaitUntilTerminated, ReviewCode) then
      ReviewCode := 12;
    { Only explicit early transport unavailability (no native selector was
      shown) may offer a fresh A-only decision. Never downgrade a selected
      or failed B/C review to program-only removal. }
    if IsAdminInstallMode and (ReviewCode = 13) then begin
      if not ServiceRecoveryMarkerPresent and ServiceRegistrationAbsent and ConfirmProgramOnlyUninstall then ReviewCode := 0
      else ReviewCode := 11;
    end;
    if IsAdminInstallMode and not ServiceRegistrationAbsent then Abort;
    { Even program-only fallback cannot strand protected recovery evidence. }
    if IsAdminInstallMode and ServiceRecoveryMarkerPresent then Abort;
    if (ReviewCode <> 0) and (ReviewCode <> 10) then begin
      if ReviewCode = 14 then
        MsgBox('데이터 삭제 범위를 검토하지 못했습니다. 삭제를 시작하지 않았으며 프로그램은 유지합니다. [AWQM review: 14]', mbError, MB_OK)
      else if ReviewCode = 13 then
        MsgBox('현재 사용자 확인 또는 제거 권한을 검증하지 못했습니다. 프로그램 제거를 중단합니다. [AWQM review: 13]', mbError, MB_OK)
      else if ReviewCode <> 11 then
        MsgBox('제거 범위 또는 안전 조건을 확인하지 못했습니다. 프로그램 제거를 중단합니다. [AWQM review: 12]', mbError, MB_OK);
      Abort;
    end;
  end;
  if CurUninstallStep <> usPostUninstall then Exit;
  RunKey := 'Software\Microsoft\Windows\CurrentVersion\Run';
  if RegQueryStringValue(HKCU, RunKey, 'AWQM Desktop', Saved) and
     (CompareText(Saved, '"' + ExpandConstant('{app}\AWQM.exe') + '" --start-in-tray') = 0) then
    RegDeleteValue(HKCU, RunKey, 'AWQM Desktop');
end;
