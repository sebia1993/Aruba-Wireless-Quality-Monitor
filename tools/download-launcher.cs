// Public download entry point; the installed AWQM.exe remains the application.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

internal enum InstallStatus
{
    Missing = 0,
    Valid = 1,
    Incomplete = 2
}

internal enum LaunchDecision
{
    RunSetup = 0,
    LaunchUser = 1,
    LaunchMachine = 2,
    PromptRepairUser = 3,
    ErrorMachineIncomplete = 4
}

internal sealed class InstallCheck
{
    internal readonly InstallStatus Status;
    internal readonly Version Version;
    internal readonly string Directory;
    internal readonly string Reason;

    private InstallCheck(InstallStatus status, Version version, string directory, string reason)
    {
        Status = status;
        Version = version;
        Directory = directory;
        Reason = reason;
    }

    internal static InstallCheck Missing(string directory)
    {
        return new InstallCheck(InstallStatus.Missing, null, directory, null);
    }

    internal static InstallCheck Valid(string directory, Version version)
    {
        return new InstallCheck(InstallStatus.Valid, version, directory, null);
    }

    internal static InstallCheck Incomplete(string directory, string reason)
    {
        return new InstallCheck(InstallStatus.Incomplete, null, directory, reason);
    }
}

internal static class DownloadLauncher
{
    private const string Title = "Aruba Wireless Quality Monitor";
    private const string ServiceRegistryKey = @"SYSTEM\CurrentControlSet\Services\AWQM";
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr FindWindow(string className, string title);

    internal static Version ParseVersion(string value)
    {
        Version result;
        if (value == null || value.Length > 64 ||
            !Version.TryParse(value.Trim(), out result) || result.Build < 0 || result.Revision >= 0)
            throw new InvalidDataException("AWQM 버전 정보가 올바르지 않습니다.");
        return result;
    }

    // 0: install/update; 1: user app; 2: machine app.
    internal static int SelectExisting(Version bundled, Version user, Version machine)
    {
        if (user != null && user >= bundled && (machine == null || user >= machine)) return 1;
        if (machine != null && machine >= bundled) return 2;
        return 0;
    }

    internal static InstallCheck InspectDirectory(string directory)
    {
        string exe = Path.Combine(directory, "AWQM.exe");
        string marker = Path.Combine(directory, "VERSION.txt");
        string runtime = Path.Combine(directory, "_internal");
        bool hasExe = File.Exists(exe);
        bool hasMarker = File.Exists(marker);
        bool hasRuntime = Directory.Exists(runtime);
        if (!hasExe && !hasMarker) return InstallCheck.Missing(directory);

        var issues = new List<string>();
        if (!hasExe) issues.Add("AWQM.exe 누락");
        if (!hasMarker) issues.Add("VERSION.txt 누락");
        if (!hasRuntime) issues.Add("_internal 폴더 누락");
        Version parsed = null;
        if (hasMarker)
        {
            if (new FileInfo(marker).Length > 64)
            {
                issues.Add("VERSION.txt 크기 초과(64바이트 초과)");
            }
            else
            {
                try { parsed = ParseVersion(File.ReadAllText(marker)); }
                catch (InvalidDataException) { issues.Add("VERSION.txt 버전 형식 오류"); }
                catch (IOException) { issues.Add("VERSION.txt 읽기 실패"); }
                catch (UnauthorizedAccessException) { issues.Add("VERSION.txt 접근 권한 없음"); }
            }
        }
        if (issues.Count > 0)
            return InstallCheck.Incomplete(directory, String.Join(", ", issues.ToArray()));
        return InstallCheck.Valid(directory, parsed);
    }

    internal static LaunchDecision DecideAction(
        Version bundled, InstallCheck user, InstallCheck machine, bool serviceRegistered)
    {
        Version userVersion = user.Status == InstallStatus.Valid ? user.Version : null;
        Version machineVersion = machine.Status == InstallStatus.Valid ? machine.Version : null;
        if (user.Status == InstallStatus.Valid && userVersion >= bundled)
        {
            if (machineVersion != null && machineVersion > userVersion) return LaunchDecision.LaunchMachine;
            return LaunchDecision.LaunchUser;
        }
        if (user.Status == InstallStatus.Incomplete)
            return LaunchDecision.PromptRepairUser;
        if (machineVersion != null && machineVersion >= bundled)
            return LaunchDecision.LaunchMachine;
        if (machine.Status == InstallStatus.Incomplete && serviceRegistered)
            return LaunchDecision.ErrorMachineIncomplete;
        return LaunchDecision.RunSetup;
    }

    internal static string BuildRepairPrompt(InstallCheck check)
    {
        return "기존 AWQM 설치가 불완전합니다." + Environment.NewLine +
            "경로: " + check.Directory + Environment.NewLine +
            "원인: " + check.Reason + Environment.NewLine + Environment.NewLine +
            "지금 복구 설치를 진행할까요?";
    }

    internal static string BuildMachineIncompleteMessage(InstallCheck check)
    {
        return "기존 AWQM 서비스 설치가 불완전합니다. 관리자에게 설치 상태를 확인하세요." + Environment.NewLine +
            "경로: " + check.Directory + Environment.NewLine +
            "원인: " + check.Reason;
    }

    private static bool IsServiceRegistered()
    {
        try
        {
            using (RegistryKey key = Registry.LocalMachine.OpenSubKey(ServiceRegistryKey, false))
                return key != null;
        }
        catch (UnauthorizedAccessException) { return true; }
        catch (SecurityException) { return true; }
    }

    private static bool IsRunningFromDirectory(string directory)
    {
        string exe = Path.Combine(directory, "AWQM.exe");
        return String.Equals(
            Path.GetFullPath(exe),
            Path.GetFullPath(Assembly.GetExecutingAssembly().Location),
            StringComparison.OrdinalIgnoreCase);
    }

    private static bool Elevated()
    {
        using (WindowsIdentity id = WindowsIdentity.GetCurrent())
            return new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator);
    }

    private static int LaunchInstalled(string directory)
    {
        string exe = Path.Combine(directory, "AWQM.exe");
        if (IsRunningFromDirectory(directory))
            throw new InvalidOperationException("다운로드 EXE를 설치 폴더 안의 AWQM.exe에 덮어쓰지 마세요. 다른 폴더로 옮긴 뒤 실행하세요.");
        using (Process process = Process.Start(new ProcessStartInfo(exe) {
            WorkingDirectory = directory, UseShellExecute = false, CreateNoWindow = true }))
        {
            if (process == null) throw new InvalidOperationException("AWQM을 시작할 수 없습니다.");
        }
        return 0;
    }

    // Quote for Windows CreateProcess, including trailing slashes and embedded quotes.
    internal static string Quote(string arg)
    {
        var result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char ch in arg)
        {
            if (ch == '\\') { slashes++; continue; }
            if (ch == '"') result.Append('\\', slashes * 2 + 1);
            else result.Append('\\', slashes);
            result.Append(ch);
            slashes = 0;
        }
        return result.Append('\\', slashes * 2).Append('"').ToString();
    }

    private static int RunSetup(string[] args, bool elevated)
    {
        // Never use a user-writable temporary parent for an already-elevated process.
        string parent = elevated ? Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles) : Path.GetTempPath();
        string directory = Path.Combine(parent, "AWQM-bootstrap-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        string setup = Path.Combine(directory, "AWQM-Setup.exe");
        try
        {
            byte[] expected;
            using (Stream resource = Assembly.GetExecutingAssembly().GetManifestResourceStream("AWQM.Setup"))
            {
                if (resource == null) throw new InvalidDataException("내장 설치 파일이 누락되었습니다.");
                using (var sha = SHA256.Create()) expected = sha.ComputeHash(resource);
                resource.Position = 0;
                using (var output = new FileStream(setup, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                    resource.CopyTo(output);
            }
            // Verify the embedded payload and prevent modification while it executes.
            using (var locked = new FileStream(setup, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                using (var sha = SHA256.Create())
                    if (!expected.SequenceEqual(sha.ComputeHash(locked)))
                        throw new InvalidDataException("내장 설치 파일 검증에 실패했습니다.");
                using (Process process = Process.Start(new ProcessStartInfo(setup) {
                    Arguments = String.Join(" ", args.Select(Quote)),
                    WorkingDirectory = directory, UseShellExecute = true }))
                {
                    if (process == null) throw new InvalidOperationException("설치 프로그램을 시작할 수 없습니다.");
                    process.WaitForExit();
                    return process.ExitCode;
                }
            }
        }
        finally
        {
            try { File.Delete(setup); Directory.Delete(directory, false); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            bool elevated = Elevated();
            // Explicit options preserve the admin/service/silent installation contract.
            if (args.Any(arg => arg.StartsWith("--", StringComparison.Ordinal))) return 2;
            if (args.Length != 0) return RunSetup(args, elevated);
            if (elevated)
                throw new InvalidOperationException("일반 사용자 권한으로 실행하세요. 서비스 설치는 /ALLUSERS를 사용하세요.");
            string sid;
            using (WindowsIdentity id = WindowsIdentity.GetCurrent()) sid = id.User.Value;
            using (var gate = new Mutex(false, @"Local\AWQM.Download." + sid))
            {
                bool acquired = false;
                try
                {
                    try { acquired = gate.WaitOne(TimeSpan.FromMinutes(3)); }
                    catch (AbandonedMutexException) { acquired = true; }
                    if (!acquired) throw new InvalidOperationException("다른 AWQM 설치가 진행 중입니다.");
                    string user = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "AWQM");
                    string machine = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "AWQM");
                    Version bundled = ParseVersion(BuildInfo.Version);
                    InstallCheck userCheck = InspectDirectory(user);
                    InstallCheck machineCheck = InspectDirectory(machine);
                    LaunchDecision decision = DecideAction(bundled, userCheck, machineCheck, IsServiceRegistered());
                    if (decision == LaunchDecision.LaunchUser) return LaunchInstalled(user);
                    if (decision == LaunchDecision.LaunchMachine) return LaunchInstalled(machine);
                    if (decision == LaunchDecision.ErrorMachineIncomplete)
                        throw new InvalidDataException(BuildMachineIncompleteMessage(machineCheck));
                    if (IsRunningFromDirectory(user))
                        throw new InvalidOperationException("다운로드 EXE를 설치 폴더 안의 AWQM.exe에 덮어쓰지 마세요. 다른 폴더로 옮긴 뒤 실행하세요.");
                    if (decision == LaunchDecision.PromptRepairUser)
                    {
                        DialogResult answer = MessageBox.Show(
                            BuildRepairPrompt(userCheck),
                            Title,
                            MessageBoxButtons.YesNo,
                            MessageBoxIcon.Warning);
                        if (answer != DialogResult.Yes) return 1;
                    }
                    // Do not terminate the user's running collector or overwrite its executable.
                    if (FindWindow("AWQM.Desktop", Title) != IntPtr.Zero)
                        throw new InvalidOperationException("업데이트하려면 트레이에서 AWQM 종료를 선택한 뒤 다시 실행하세요.");
                    return RunSetup(new string[0], false);
                }
                finally { if (acquired) gate.ReleaseMutex(); }
            }
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 1;
        }
    }
}
