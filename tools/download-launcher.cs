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
using Microsoft.Win32.SafeHandles;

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

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern bool PostMessage(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);
    [DllImport("kernel32.dll")]
    private static extern SafeWaitHandle OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern bool QueryFullProcessImageName(SafeWaitHandle process, uint flags, StringBuilder path, ref int size);
    [DllImport("advapi32.dll")]
    private static extern bool OpenProcessToken(SafeWaitHandle process, uint access, out IntPtr token);
    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")]
    private static extern uint WaitForSingleObject(SafeWaitHandle handle, int milliseconds);
    [DllImport("kernel32.dll")]
    private static extern bool GetExitCodeProcess(SafeWaitHandle process, out uint code);

    [DllImport("kernel32.dll")]
    private static extern bool TerminateProcess(SafeWaitHandle process, uint exitCode);

    private const uint ForcedUpdateExit = 105;

    // Only the standard per-user target can be matched to this desktop.
    // Machine/service staging and custom destinations have separate owners.
    internal static bool IsDefaultUserSetup(string[] args, bool elevated)
    {
        if (elevated) return false;
        foreach (string arg in args)
        {
            switch (arg.Split('=')[0].ToUpperInvariant())
            {
                case "/ALLUSERS": case "/DIR": case "/LOADINF": case "/HELP": case "/?":
                    return false;
            }
        }
        return true;
    }

    internal static void RequestDesktopExit(string target, string image, bool sameUser, Func<bool> post,
                                             Func<int, uint> wait, Func<bool> force, Func<uint> exitCode)
    {
        if (!sameUser || !String.Equals(target, image, StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("실행 중인 AWQM이 현재 사용자의 설치본과 다릅니다. 실행 위치와 Windows 계정을 확인하세요.");
        if (!post())
            throw new InvalidOperationException("기존 AWQM의 종료 요청을 보낼 수 없습니다. 실행 중인 앱과 권한을 확인하세요.");

        const uint WaitTimeout = 0x102;
        uint status = wait(5000);
        bool forced = false;
        if (status == WaitTimeout)
        {
            // An exit can race the timeout. Never terminate on a wait error.
            status = wait(0);
            if (status == WaitTimeout)
            {
                forced = force();
                // Termination is asynchronous. Do not start copying while any
                // pending I/O or application handles are still being released.
                status = wait(forced ? 10000 : 0);
            }
        }
        if (status != 0)
            throw new InvalidOperationException("실행 중인 AWQM을 종료할 수 없어 설치를 중단했습니다. 앱과 권한을 확인하세요.");
        uint code = exitCode();
        if (code != 0 && !(forced && code == ForcedUpdateExit))
            throw new InvalidOperationException("기존 AWQM이 예기치 않게 종료되었습니다. 이력 저장 상태를 확인한 뒤 다시 시도하세요.");
    }

    private static bool DesktopMutexExists(string sid)
    {
        Mutex instance;
        if (!Mutex.TryOpenExisting(@"Local\AWQM.Desktop." + sid, out instance)) return false;
        instance.Dispose();
        return true;
    }

    private static void PrepareUserDesktop()
    {
        string directory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "AWQM");
        if (IsRunningFromDirectory(directory))
            throw new InvalidOperationException("다운로드 EXE를 설치 폴더 밖으로 옮겨서 실행하세요.");
        string target = Path.Combine(directory, "AWQM.exe");
        SecurityIdentifier user;
        using (WindowsIdentity current = WindowsIdentity.GetCurrent()) user = current.User;

        // The single-instance mutex is created before the tray window and
        // released after shutdown. Don't install through either transition.
        IntPtr hwnd = FindWindow("AWQM.Desktop", Title);
        for (int i = 0; hwnd == IntPtr.Zero && DesktopMutexExists(user.Value); ++i)
        {
            if (i >= 100)
                throw new InvalidOperationException("AWQM이 시작 또는 종료 중입니다. 잠시 후 업데이트를 다시 실행하세요.");
            Thread.Sleep(100);
            hwnd = FindWindow("AWQM.Desktop", Title);
        }
        if (hwnd == IntPtr.Zero) return;

        const string unverified = "실행 중인 AWQM의 설치 경로나 계정을 확인할 수 없습니다. 트레이에서 AWQM 종료를 선택한 뒤 다시 시도하세요.";
        uint pid;
        if (GetWindowThreadProcessId(hwnd, out pid) == 0 || pid == 0)
            throw new InvalidOperationException(unverified);
        // Hold the same handle from identity checks to final exit. Never
        // reopen by PID, target all processes by name or control a service.
        const uint access = 0x00100000 | 0x1000 | 0x0001; // synchronize, query limited information, terminate
        using (SafeWaitHandle process = OpenProcess(access, false, pid))
        {
            int size = 32768;
            var image = new StringBuilder(size);
            IntPtr token;
            if (process.IsInvalid || !QueryFullProcessImageName(process, 0, image, ref size)
                || !OpenProcessToken(process, 0x0008, out token))
                throw new InvalidOperationException(unverified);
            bool sameUser;
            try
            {
                using (WindowsIdentity owner = new WindowsIdentity(token))
                    sameUser = user.Equals(owner.User);
            }
            finally { CloseHandle(token); }

            RequestDesktopExit(target, image.ToString(), sameUser, () => {
                uint ownerPid;
                // WM_COMMAND / DesktopWindow.CLOSE is the tray's explicit exit.
                // WM_CLOSE only hides the dashboard and leaves collection running.
                return FindWindow("AWQM.Desktop", Title) == hwnd
                    && GetWindowThreadProcessId(hwnd, out ownerPid) != 0 && ownerPid == pid
                    && PostMessage(hwnd, 0x0111, new IntPtr(105), IntPtr.Zero);
            }, timeout => WaitForSingleObject(process, timeout),
               () => TerminateProcess(process, ForcedUpdateExit), () => {
                uint code;
                if (!GetExitCodeProcess(process, out code))
                    throw new InvalidOperationException("기존 AWQM의 종료 결과를 확인할 수 없어 설치를 중단했습니다.");
                return code;
            });
            if (FindWindow("AWQM.Desktop", Title) != IntPtr.Zero || DesktopMutexExists(user.Value))
                throw new InvalidOperationException("다른 AWQM이 실행 중이어서 설치를 중단했습니다. 앱을 닫고 다시 시도하세요.");
        }
    }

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
                // Close only after the embedded setup is verified and locked.
                if (IsDefaultUserSetup(args, elevated)) PrepareUserDesktop();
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
                    return RunSetup(new string[0], false);
                }
                finally { if (acquired) gate.ReleaseMutex(); }
            }
        }
        catch (Exception ex)
        {
            if (args.Any(arg => String.Equals(arg, "/SILENT", StringComparison.OrdinalIgnoreCase)
                             || String.Equals(arg, "/VERYSILENT", StringComparison.OrdinalIgnoreCase)
                             || String.Equals(arg, "/SUPPRESSMSGBOXES", StringComparison.OrdinalIgnoreCase)))
                Console.Error.WriteLine(ex.Message);
            else
                MessageBox.Show(ex.Message, Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 1;
        }
    }
}
