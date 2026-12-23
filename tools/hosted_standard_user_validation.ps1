[CmdletBinding()]
param([Parameter(Mandatory)][string]$Installer,
      [Parameter(Mandatory)][string]$Output,
      [Parameter(Mandatory)][string]$Previous,
      [switch]$FieldRC,
      [switch]$UnresponsiveDesktop,
      [string]$OperationsManifest,
      [ValidateSet('A','B','C','HISTORY','BACKED_HISTORY','BACKED_FULL','RECOVERY_HISTORY','RECOVERY_FULL')][string]$DataUninstallChoice,
      [string]$PreviousVersion = '1.0.12')
$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'This fixture is restricted to disposable GitHub-hosted runners.'
}
if ($UnresponsiveDesktop -and (!$FieldRC -or $PreviousVersion -ne '1.0.50' -or $OperationsManifest)) {
    throw 'Unresponsive GUI validation requires the pinned idle desktop.'
}
if ($DataUninstallChoice -and ($FieldRC -or $UnresponsiveDesktop -or $OperationsManifest)) {
    throw 'Positive data removal requires a separate disposable account and fixture.'
}
$installerPath = (Resolve-Path -LiteralPath $Installer).Path
$previousPath = (Resolve-Path -LiteralPath $Previous).Path
$python = (Get-Command python.exe).Source
$name = 'AwqmDesk' + [guid]::NewGuid().ToString('N').Substring(0,8)
$root = Join-Path $env:ProgramData ('AWQM-CI-' + [guid]::NewGuid().ToString('N'))
$receiptDir = Join-Path $root 'results'
$receipt = Join-Path $receiptDir 'result.json'
$outputPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Output)
$created = $false
# Start-Process with alternate credentials may pass the parent's environment
# to the secondary logon. Use the native API with a NULL environment block,
# so Windows creates the environment from the disposable user's loaded profile.
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Security;
using System.Text;

public static class AwqmCiLogon {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct StartupInfo {
        public uint cb;
        public string reserved, desktop, title;
        public uint x, y, xSize, ySize, xChars, yChars, fill, flags;
        public ushort show, reserved2;
        public IntPtr reservedPtr, stdIn, stdOut, stdErr;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessInfo {
        public IntPtr process, thread;
        public uint pid, tid;
    }
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool CreateProcessWithLogonW(
        string user, string domain, IntPtr password, uint logonFlags,
        string application, StringBuilder commandLine, uint creationFlags,
        IntPtr environment, string directory, ref StartupInfo startup, out ProcessInfo info);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetExitCodeProcess(IntPtr process, out uint exitCode);
    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool TerminateProcess(IntPtr process, uint code);
    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr handle);

    public static uint Run(string user, string domain, SecureString password,
                           string executable, string arguments, string directory, uint timeout) {
        var startup = new StartupInfo();
        startup.cb = (uint)Marshal.SizeOf(typeof(StartupInfo));
        var command = new StringBuilder("\"" + executable + "\" " + arguments);
        ProcessInfo info;
        IntPtr plain = Marshal.SecureStringToGlobalAllocUnicode(password);
        try {
            if (!CreateProcessWithLogonW(user, domain, plain, 1, executable, command, 0,
                                         IntPtr.Zero, directory, ref startup, out info))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Disposable user logon failed");
        } finally {
            Marshal.ZeroFreeGlobalAllocUnicode(plain);
        }
        CloseHandle(info.thread);
        try {
            uint wait = WaitForSingleObject(info.process, timeout);
            if (wait == 0x102) {
                TerminateProcess(info.process, 1);
                WaitForSingleObject(info.process, 10000);
                throw new TimeoutException("Standard-user test exceeded its deadline");
            }
            if (wait != 0)
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Fixture process wait failed");
            uint code;
            if (!GetExitCodeProcess(info.process, out code))
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Fixture exit code unavailable");
            return code;
        } finally {
            CloseHandle(info.process);
        }
    }
}
'@
try {
    $password = ConvertTo-SecureString (([guid]::NewGuid().ToString('N')) + 'aA1!') -AsPlainText -Force
    $user = New-LocalUser -Name $name -Password $password -Description 'Disposable AWQM CI standard-user fixture'
    $created = $true
    $users = Get-LocalGroup -SID 'S-1-5-32-545'
    Add-LocalGroupMember -Group $users.Name -Member $user -ErrorAction SilentlyContinue
    $sid = $user.SID.Value
    New-Item -ItemType Directory -Path $root,$receiptDir -Force | Out-Null
    Copy-Item -LiteralPath $installerPath -Destination (Join-Path $root 'AWQM.exe')
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'installed_app_validation.py') -Destination $root
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'uninstall_singleton_observation.py') -Destination $root
    Copy-Item -LiteralPath $previousPath -Destination (Join-Path $root 'AWQM-Setup.exe')
    Copy-Item -LiteralPath (Join-Path (Split-Path $PSScriptRoot -Parent) 'awqm\dpapi.py') -Destination (Join-Path $root 'fixture_dpapi.py')
    if ($DataUninstallChoice) {
        # Build the dataset from this exact checkout outside the installed
        # user's profile; transfer only sealed synthetic DB/backup files.
        $richSource = Join-Path $root 'rich-fixture'
        & $python -m tools.hosted_reset_rich_fixture $richSource
        if ($LASTEXITCODE -ne 0) { throw 'Exact-source rich fixture generation failed' }
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'hosted_reset_rich_observation.py') -Destination $root
        if ($DataUninstallChoice -in @('RECOVERY_HISTORY','RECOVERY_FULL')) {
            Copy-Item -LiteralPath (Join-Path (Split-Path $PSScriptRoot -Parent) 'awqm') -Destination (Join-Path $root 'awqm') -Recurse
        }
    }
    & icacls.exe $root /grant ("*" + $sid + ':(OI)(CI)RX') | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Fixture read ACL failed' }
    & icacls.exe $receiptDir /grant ("*" + $sid + ':(OI)(CI)M') | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Fixture result ACL failed' }
    $sourceIcon = Join-Path (Split-Path $PSScriptRoot -Parent) 'awqm/assets/app.ico'
    Copy-Item -LiteralPath $sourceIcon -Destination (Join-Path $root 'expected-app.ico')
    $mode = if ($FieldRC) { '--hosted-rc-upgrade' } else { '--hosted-standard-user' }
    if ($UnresponsiveDesktop) { $mode = '--hosted-unresponsive-upgrade' }
    if ($DataUninstallChoice) { $mode = '--hosted-data-uninstall' }
    $args = '"{0}" {1} "{2}" "{3}" "{4}" "{5}"' -f (Join-Path $root 'installed_app_validation.py'),$mode,(Join-Path $root 'AWQM.exe'),$receipt,$name,(Join-Path $root 'AWQM-Setup.exe')
    $version = (Get-Content (Join-Path $PSScriptRoot '../VERSION.txt') -Raw).Trim()
    if ($FieldRC) { $args += " $version" }
    if ($DataUninstallChoice) { $args += " $DataUninstallChoice" }
    if ($OperationsManifest) {
        $policyFixture = Join-Path $root 'synthetic-radio-validation.json'
        Copy-Item -LiteralPath $OperationsManifest -Destination $policyFixture
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'unified_installed_trial.py') -Destination $root
        $args += ' "' + $policyFixture + '"'
    }
    $exitCode = [AwqmCiLogon]::Run($name, $env:COMPUTERNAME, $password, $python, $args, $root, 480000)
    if (!(Test-Path -LiteralPath $receipt)) { throw "No standard-user evidence (exit $exitCode)" }
    Copy-Item -LiteralPath $receipt -Destination $outputPath
    $result = Get-Content -LiteralPath $receipt -Raw -Encoding utf8 | ConvertFrom-Json
    if ($DataUninstallChoice -in @('RECOVERY_HISTORY','RECOVERY_FULL')) {
        $proof=$result.packaged_partial_recovery
        $qualified=$result.first_install -and $proof.background_fenced -and $proof.decline_unchanged -and $proof.actual_prompt -and $proof.marker_retired -and $proof.fresh_exact_relaunch -and $proof.external_preserved
        if ($DataUninstallChoice -eq 'RECOVERY_HISTORY') { $qualified=$qualified -and $proof.exact_disposition -eq 'rollback' -and $proof.phase -eq 'sealed' -and $proof.rich_fixture.automatic_events_preserved -and $proof.rich_fixture.manual_records_preserved -and $proof.rich_fixture.internal_backup_preserved }
        else { $qualified=$qualified -and $proof.exact_disposition -eq 'commit' -and $proof.phase -eq 'closeout' -and $proof.rich_fixture.automatic_events_removed -and $proof.rich_fixture.manual_records_removed -and $proof.rich_fixture.internal_backup_removed }
    } elseif ($DataUninstallChoice -eq 'BACKED_FULL') {
        $proof = $result.packaged_full_reset_restart
        $qualified = $result.first_install -and $proof.first_run -and $proof.marker_retired -and $proof.collection_idle -and $proof.exe_unchanged -and $proof.backed_partial_verified -and $proof.backed_cancellation_unchanged -and $proof.external_backups_preserved -eq 2 -and $proof.rich_fixture.automatic_events_removed -and $proof.rich_fixture.manual_records_removed -and $proof.rich_fixture.internal_backup_removed
    } elseif ($DataUninstallChoice -in @('HISTORY','BACKED_HISTORY')) {
        $proof = $result.packaged_history_reset_restart
        $qualified = $result.first_install -and $proof.history_removed -and $proof.registered_devices_preserved -and
            $proof.settings_preserved -and $proof.collection_idle -and $proof.marker_retired -and $proof.exe_unchanged -and
            $proof.old_pid -gt 0 -and $proof.new_pid -gt 0 -and $proof.old_pid -ne $proof.new_pid -and
            $proof.rich_fixture.automatic_events_removed -and $proof.rich_fixture.manual_records_preserved -and $proof.rich_fixture.internal_backup_preserved
        if ($DataUninstallChoice -eq 'BACKED_HISTORY') { $qualified = $qualified -and $proof.backed_partial_verified -and $proof.backed_cancellation_unchanged -and $proof.external_backups_preserved -eq 2 }
    } elseif ($DataUninstallChoice) {
        $proof = $result.native_data_uninstall
        $qualified = $result.first_install -and $proof.choice -eq $DataUninstallChoice -and
            $proof.unknown_preserved -and $proof.outside_preserved -and
            $proof.program_removed -and $proof.registration_removed
        if ($DataUninstallChoice -eq 'A') {
            $qualified = $qualified -and $proof.history_preserved -and !$proof.history_removed -and $proof.settings_preserved -and !$proof.settings_removed -and
                $result.native_reinstall.same_candidate -and $result.native_reinstall.registered_device_preserved -and $result.native_reinstall.history_preserved
        } elseif ($DataUninstallChoice -eq 'B') {
            $qualified = $qualified -and $proof.history_removed -and $proof.settings_preserved -and !$proof.settings_removed
        } else {
            $qualified = $qualified -and $proof.history_removed -and $proof.settings_removed -and !$proof.settings_preserved
        }
        $rich = $proof.rich_fixture
        $reinstalledRich = $result.native_reinstall.rich_fixture
        if ($DataUninstallChoice -eq 'A') {
            $qualified = $qualified -and $rich.automatic_events_preserved -and $rich.manual_records_preserved -and $rich.internal_backup_preserved -and
                $reinstalledRich.automatic_events_preserved -and $reinstalledRich.manual_records_preserved -and $reinstalledRich.internal_backup_preserved
        } elseif ($DataUninstallChoice -eq 'B') {
            $qualified = $qualified -and $rich.automatic_events_removed -and $rich.manual_records_preserved -and $rich.internal_backup_preserved -and
                $reinstalledRich.automatic_events_removed -and $reinstalledRich.manual_records_preserved -and $reinstalledRich.internal_backup_preserved
        } else {
            $qualified = $qualified -and $rich.automatic_events_removed -and $rich.manual_records_removed -and $rich.internal_backup_removed -and
                $reinstalledRich.automatic_events_removed -and $reinstalledRich.manual_records_removed -and $reinstalledRich.internal_backup_removed
        }
    } elseif ($FieldRC) {
        $proof = $result.previous_rc_upgrade
        $qualified = $proof.settings_preserved -and $proof.host_keys_preserved -and $proof.from_version -eq $PreviousVersion -and
            $proof.to_version -eq $version -and $proof.baseline_sha256 -eq (Get-FileHash -LiteralPath $previousPath).Hash.ToLowerInvariant()
        if ($PreviousVersion -in @('1.0.50', '1.0.52', '1.0.62', '1.0.63')) {
            $qualified = $qualified -and $proof.history_preserved -and
                $proof.previous_pid -gt 0 -and $proof.new_pid -gt 0 -and $proof.previous_pid -ne $proof.new_pid
            if ($UnresponsiveDesktop) {
                $qualified = $qualified -and $proof.unresponsive_fixture -and !$proof.automatic_clean_exit -and
                    $proof.previous_exit_code -eq 105 -and $proof.exit_wait_ms -ge 4500
            } else {
                $qualified = $qualified -and $proof.automatic_clean_exit -and $proof.previous_exit_code -eq 0
            }
        }
    } else {
        $qualified = $result.first_install -and $result.same_download_no_reinstall -and $result.duplicate_window_restored -and
            $result.start_menu_relaunch -and $result.uninstall_verified -and $result.v047_upgrade_preserves_settings -and $result.uninstall_preserves_user_settings -and
            $result.uninstall_empty_history.actual_clone_lifetime.empty_history_blocked -and
            $result.uninstall_data_preview_cancel.B.actual_clone_lifetime.profile_byte_exact -and
            $result.uninstall_data_preview_cancel.C.actual_clone_lifetime.profile_byte_exact
    }
    $icon = $result.desktop_shortcut_icon
    # Recovery-only trials have their own exact native semantic evidence.
    # All normal uninstall/reset choices still require their prior FULL trial.
    if ($DataUninstallChoice -and $DataUninstallChoice -notin @('RECOVERY_HISTORY','RECOVERY_FULL')) {
        $fullRich = $result.packaged_full_reset_restart.rich_fixture
        $qualified = $qualified -and $fullRich.automatic_events_removed -and $fullRich.manual_records_removed -and $fullRich.internal_backup_removed
    }
    $qualified = $qualified -and $icon.single_link -and $icon.target_and_working_dir_match -and $icon.source_icon_verified -and
        $icon.icon_index -eq 0 -and $icon.icon_sha256 -eq (Get-FileHash -LiteralPath $sourceIcon).Hash.ToLowerInvariant()
    if ($OperationsManifest) {
        $unified = $result.unified_operations
        $qualified = $qualified -and $unified.service_missing -and $unified.restart_unchanged -and
            $unified.observed_radios -eq 2 -and $unified.persisted_samples -ge 1 -and
            $unified.incident_timeline -and $unified.exact_recent_capture -and $unified.history_and_incident_csv_html -and
            $unified.standard_user_binary_rollback_and_reupgrade
    }
    if ($exitCode -ne 0 -or !$result.passed -or !$qualified -or
        $result.installer_sha256 -ne (Get-FileHash -LiteralPath $installerPath).Hash.ToLowerInvariant()) {
        $phase = if (Test-Path -LiteralPath (Join-Path $receiptDir 'result.phase')) { Get-Content -LiteralPath (Join-Path $receiptDir 'result.phase') -Raw } else { 'unknown' }
        throw "Standard-user launch qualification failed in phase $phase : $($result.error)"
    }
    Write-Host "Standard-user qualification passed ($mode)."
} finally {
    if (!(Test-Path -LiteralPath $outputPath) -and (Test-Path -LiteralPath $receipt)) {
        Copy-Item -LiteralPath $receipt -Destination $outputPath -ErrorAction SilentlyContinue
    }
    if ($created) { Remove-LocalUser -Name $name -ErrorAction SilentlyContinue }
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue }
}
