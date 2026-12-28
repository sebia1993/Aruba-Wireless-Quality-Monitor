[Setup]
AppId={{39E547C5-189F-47E5-AC56-0881E132A87D}
AppName=Aruba Wireless Quality Monitor
AppVersion={#ProductVersion}
AppPublisher=Aruba Wireless Quality Monitor contributors
AppPublisherURL=https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor
DefaultDirName={autopf}\AWQM
ShowLanguageDialog=no
LanguageDetectionMethod=uilanguage
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableFinishedPage=yes
UsePreviousAppDir=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.22000
OutputBaseFilename=AWQM-Setup
SetupIconFile={#AppIcon}
Compression=lzma2
SolidCompression=yes
CloseApplications=no
RestartApplications=no
Uninstallable=yes
UninstallFilesDir={autopf}\AWQM Setup\Uninstall
UninstallDisplayIcon={app}\AWQM.exe
WizardStyle=modern
VersionInfoVersion={#ProductVersion}.0

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Remove known retired files shipped by earlier in-place installations.
Type: files; Name: "{app}\_internal\awqm\static\index.html"
Type: files; Name: "{app}\_internal\awqm\static\app.js"
Type: files; Name: "{app}\capacity-result.json"
Type: files; Name: "{app}\https-result.json"
Type: files; Name: "{app}\retained-result.json"
Type: files; Name: "{app}\lifecycle-result.json"
Type: files; Name: "{app}\ssh-validation-result.json"
Type: files; Name: "{app}\docs\ENGINE_DEMO.md"
Type: files; Name: "{app}\docs\SECURITY_PREVIEW.md"
Type: files; Name: "{app}\docs\CI_WORKFLOW.md"
Type: files; Name: "{app}\docs\DEPENDENCY_AUDIT.md"
Type: files; Name: "{app}\docs\DESIGN.md"
Type: files; Name: "{app}\docs\ENGINE.md"
Type: files; Name: "{app}\docs\FOLLOWUP_ACCEPTANCE.md"
Type: files; Name: "{app}\docs\FOLLOWUP_DEVELOPMENT_REPORT_KO.md"
Type: files; Name: "{app}\docs\HISTORY.md"
Type: files; Name: "{app}\docs\PROGRESS.md"
Type: files; Name: "{app}\docs\REMAINING_DEVELOPMENT_REPORT_KO.md"
Type: files; Name: "{app}\docs\STATUS.md"
Type: files; Name: "{app}\docs\V1_REQUIREMENTS_TRACKER.md"
Type: files; Name: "{app}\docs\VALIDATION.md"
Type: files; Name: "{app}\docs\superpowers\plans\2026-11-25-device-settings.md"
Type: files; Name: "{app}\docs\superpowers\specs\2026-11-25-device-settings-design.md"
Type: files; Name: "{app}\docs\DATA_ROLLBACK.md"
Type: files; Name: "{app}\docs\PACKAGE_STAGE.md"
Type: files; Name: "{app}\docs\PROGRAM_SWITCH.md"
Type: files; Name: "{app}\docs\UPDATE_SNAPSHOT.md"
Type: files; Name: "{app}\docs\WINDOWS_SERVICE.md"

[Icons]
Name: "{autoprograms}\Aruba Wireless Quality Monitor"; Filename: "{app}\AWQM.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Aruba Wireless Quality Monitor"; Filename: "{app}\AWQM.exe"; WorkingDir: "{app}"; IconFilename: "{app}\_internal\awqm\assets\app.ico"

[Run]
Filename: "{app}\AWQM.exe"; WorkingDir: "{app}"; Flags: nowait skipifsilent runasoriginaluser; Check: CanOpenDashboard

[Code]
function CanOpenDashboard: Boolean;
begin
  Result := not IsAdmin;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if IsAdminInstallMode or
      (CompareText(ExpandConstant('{app}'), ExpandConstant('{userpf}\AWQM')) <> 0) then
    Result := 'AWQM은 현재 사용자의 기본 폴더에만 설치할 수 있습니다.'
  else if RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\AWQM') then
    Result := '기존 AWQM 서비스가 등록되어 있습니다. 중복 수집을 방지하려면 관리자에게 기존 버전의 서비스 등록 해제를 요청하세요.'
  { The launcher already requested a clean exit. Catch a restart during setup startup. }
  else if FindWindowByClassName('AWQM.Desktop') <> 0 then
    Result := 'AWQM이 실행 중입니다. 작업 표시줄 시계 옆 AWQM 아이콘을 오른쪽 클릭하고 ‘AWQM 종료’를 선택한 뒤 설치 파일을 다시 실행하세요.';
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  { Interactive Inno Setup keeps a Ready page when every earlier page is hidden. }
  if (CurPageID = wpReady) and not WizardSilent then
    PostMessage(WizardForm.NextButton.Handle, $00F5, 0, 0);  { BM_CLICK }
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  RunKey, Saved: String;
  ReviewCode: Integer;
begin
  { A silent program removal never initiates a data reset. Interactive
    deletion requires explicit scope selection and a verified result. }
  if (CurUninstallStep = usUninstall) and (not UninstallSilent) then begin
    ReviewCode := 12;
    if not Exec(ExpandConstant('{app}\AWQM.exe'), '--internal-uninstall-review',
        ExpandConstant('{app}'), SW_SHOWNORMAL, ewWaitUntilTerminated, ReviewCode) then
      ReviewCode := 12;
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
