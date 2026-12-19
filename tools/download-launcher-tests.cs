using System;
using System.IO;
internal static class LauncherPolicyTests
{
    private static Version V(string value) { return DownloadLauncher.ParseVersion(value); }
    private static void Equal(int expected, int actual)
    {
        if (expected != actual) throw new Exception("Unexpected launch action: " + actual);
    }
    private static void EqualDecision(LaunchDecision expected, LaunchDecision actual)
    {
        if (expected != actual) throw new Exception("Unexpected decision: " + actual + " (expected " + expected + ")");
    }
    private static void Assert(bool condition, string message)
    {
        if (!condition) throw new Exception(message);
    }

    private static void TestInspectDirectory()
    {
        string root = Path.Combine(Path.GetTempPath(), "awqm-launcher-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        try
        {
            string missingDir = Path.Combine(root, "missing");
            Assert(DownloadLauncher.InspectDirectory(missingDir).Status == InstallStatus.Missing, "Expected Missing for absent dir");

            string validDir = Path.Combine(root, "valid");
            Directory.CreateDirectory(Path.Combine(validDir, "_internal"));
            File.WriteAllText(Path.Combine(validDir, "AWQM.exe"), "stub");
            File.WriteAllText(Path.Combine(validDir, "VERSION.txt"), "1.0.49\n");
            InstallCheck valid = DownloadLauncher.InspectDirectory(validDir);
            Assert(valid.Status == InstallStatus.Valid && valid.Version.Equals(V("1.0.49")), "Expected Valid 1.0.49");

            string noExeDir = Path.Combine(root, "no-exe");
            Directory.CreateDirectory(Path.Combine(noExeDir, "_internal"));
            File.WriteAllText(Path.Combine(noExeDir, "VERSION.txt"), "1.0.49");
            InstallCheck noExe = DownloadLauncher.InspectDirectory(noExeDir);
            Assert(noExe.Status == InstallStatus.Incomplete && noExe.Reason.Contains("AWQM.exe 누락"), "Expected AWQM.exe missing");

            string noVersionDir = Path.Combine(root, "no-version");
            Directory.CreateDirectory(Path.Combine(noVersionDir, "_internal"));
            File.WriteAllText(Path.Combine(noVersionDir, "AWQM.exe"), "stub");
            InstallCheck noVersion = DownloadLauncher.InspectDirectory(noVersionDir);
            Assert(noVersion.Status == InstallStatus.Incomplete && noVersion.Reason.Contains("VERSION.txt 누락"), "Expected VERSION.txt missing");

            string noInternalDir = Path.Combine(root, "no-internal");
            Directory.CreateDirectory(noInternalDir);
            File.WriteAllText(Path.Combine(noInternalDir, "AWQM.exe"), "stub");
            File.WriteAllText(Path.Combine(noInternalDir, "VERSION.txt"), "1.0.49");
            InstallCheck noInternal = DownloadLauncher.InspectDirectory(noInternalDir);
            Assert(noInternal.Status == InstallStatus.Incomplete && noInternal.Reason.Contains("_internal 폴더 누락"), "Expected _internal missing");

            string hugeVersionDir = Path.Combine(root, "huge-version");
            Directory.CreateDirectory(Path.Combine(hugeVersionDir, "_internal"));
            File.WriteAllText(Path.Combine(hugeVersionDir, "AWQM.exe"), "stub");
            File.WriteAllText(Path.Combine(hugeVersionDir, "VERSION.txt"), new string('1', 65));
            InstallCheck hugeVersion = DownloadLauncher.InspectDirectory(hugeVersionDir);
            Assert(hugeVersion.Status == InstallStatus.Incomplete && hugeVersion.Reason.Contains("64바이트 초과"), "Expected oversized VERSION.txt");

            string badVersionDir = Path.Combine(root, "bad-version");
            Directory.CreateDirectory(Path.Combine(badVersionDir, "_internal"));
            File.WriteAllText(Path.Combine(badVersionDir, "AWQM.exe"), "stub");
            File.WriteAllText(Path.Combine(badVersionDir, "VERSION.txt"), "");
            InstallCheck badVersion = DownloadLauncher.InspectDirectory(badVersionDir);
            Assert(badVersion.Status == InstallStatus.Incomplete && badVersion.Reason.Contains("버전 형식 오류"), "Expected invalid version format");
        }
        finally
        {
            if (Directory.Exists(root)) Directory.Delete(root, true);
        }
    }

    private static void TestDecideAction()
    {
        Version bundled = V("1.0.49");
        InstallCheck missingUser = InstallCheck.Missing(@"C:\Users\u\AppData\Local\Programs\AWQM");
        InstallCheck missingMachine = InstallCheck.Missing(@"C:\Program Files\AWQM");
        InstallCheck oldUser = InstallCheck.Valid(missingUser.Directory, V("1.0.48"));
        InstallCheck curUser = InstallCheck.Valid(missingUser.Directory, V("1.0.49"));
        InstallCheck curMachine = InstallCheck.Valid(missingMachine.Directory, V("1.0.49"));
        InstallCheck brokenUser = InstallCheck.Incomplete(missingUser.Directory, "AWQM.exe 누락");
        InstallCheck brokenMachine = InstallCheck.Incomplete(missingMachine.Directory, "_internal 폴더 누락");

        EqualDecision(LaunchDecision.RunSetup, DownloadLauncher.DecideAction(bundled, missingUser, missingMachine, false));
        EqualDecision(LaunchDecision.RunSetup, DownloadLauncher.DecideAction(bundled, oldUser, missingMachine, false));
        EqualDecision(LaunchDecision.LaunchUser, DownloadLauncher.DecideAction(bundled, curUser, missingMachine, false));
        EqualDecision(LaunchDecision.LaunchUser, DownloadLauncher.DecideAction(bundled, curUser, brokenMachine, true));
        EqualDecision(LaunchDecision.PromptRepairUser, DownloadLauncher.DecideAction(bundled, brokenUser, missingMachine, false));
        EqualDecision(LaunchDecision.PromptRepairUser, DownloadLauncher.DecideAction(bundled, brokenUser, curMachine, false));
        EqualDecision(LaunchDecision.LaunchMachine, DownloadLauncher.DecideAction(bundled, missingUser, curMachine, true));
        EqualDecision(LaunchDecision.ErrorMachineIncomplete, DownloadLauncher.DecideAction(bundled, missingUser, brokenMachine, true));
        EqualDecision(LaunchDecision.ErrorMachineIncomplete, DownloadLauncher.DecideAction(bundled, oldUser, brokenMachine, true));
        EqualDecision(LaunchDecision.RunSetup, DownloadLauncher.DecideAction(bundled, missingUser, brokenMachine, false));
        EqualDecision(LaunchDecision.RunSetup, DownloadLauncher.DecideAction(bundled, oldUser, brokenMachine, false));

        string prompt = DownloadLauncher.BuildRepairPrompt(brokenUser);
        Assert(prompt.Contains(brokenUser.Directory) && prompt.Contains(brokenUser.Reason), "Repair prompt missing details");
        string machineMsg = DownloadLauncher.BuildMachineIncompleteMessage(brokenMachine);
        Assert(machineMsg.Contains(brokenMachine.Directory) && machineMsg.Contains(brokenMachine.Reason), "Machine error missing details");
    }

    private static void TestUpdateShutdown()
    {
        Assert(DownloadLauncher.IsDefaultUserSetup(new string[0], false), "Normal update skipped desktop exit");
        Assert(DownloadLauncher.IsDefaultUserSetup(new[] { "/CURRENTUSER", "/VERYSILENT" }, false),
               "Default current-user silent setup skipped desktop exit");
        foreach (var option in new[] { "/allusers", "/DIR=other", "/LOADINF=settings", "/?", "/HELP" })
            Assert(!DownloadLauncher.IsDefaultUserSetup(new[] { option }, false), "Unexpected exit for " + option);
        Assert(!DownloadLauncher.IsDefaultUserSetup(new string[0], true), "Elevated setup must not close a desktop");

        const string installed = @"C:\profile\Programs\AWQM\AWQM.exe";
        const uint timeout = 0x102;
        int posts = 0, forced = 0;
        Func<bool> post = () => { ++posts; return true; };
        Func<bool> force = () => { ++forced; return true; };
        Func<int, uint> exited = ms => 0;
        Func<int, uint> running = ms => timeout;
        Action<Action> blocked = action => {
            try { action(); }
            catch (InvalidOperationException) { return; }
            throw new Exception("Installer proceeded without a confirmed exit");
        };

        DownloadLauncher.RequestDesktopExit(installed, installed.ToLowerInvariant(), true, post, exited, force, () => 0);
        Assert(posts == 1 && forced == 0, "A clean exit must not be forced");
        blocked(() => DownloadLauncher.RequestDesktopExit(installed, @"C:\other\AWQM.exe", true, post, running, force, () => 0));
        blocked(() => DownloadLauncher.RequestDesktopExit(installed, installed, false, post, running, force, () => 0));
        Assert(posts == 1 && forced == 0, "A different user or installation received an exit request");

        blocked(() => DownloadLauncher.RequestDesktopExit(installed, installed, true, post, ms => 0xffffffff, force, () => 0));
        blocked(() => DownloadLauncher.RequestDesktopExit(installed, installed, true, post, exited, force, () => 105));
        DownloadLauncher.RequestDesktopExit(installed, installed, true, post, ms => ms == 0 ? 0 : timeout, force, () => 0);
        blocked(() => DownloadLauncher.RequestDesktopExit(installed, installed, true, () => false, running, force, () => 105));
        Assert(forced == 0, "An unconfirmed target, wait failure or raced exit must not trigger termination");

        var waits = new System.Collections.Generic.List<int>();
        DownloadLauncher.RequestDesktopExit(installed, installed, true, post, ms => {
            waits.Add(ms);
            return forced == 0 ? timeout : 0;
        }, force, () => 105);
        Assert(forced == 1 && waits.Count == 3 && waits[0] == 5000 && waits[1] == 0 && waits[2] == 10000,
               "Wait for cleanup, recheck the same process, force once, and confirm exit");
        blocked(() => DownloadLauncher.RequestDesktopExit(installed, installed, true, post, running, force, () => 105));
        blocked(() => DownloadLauncher.RequestDesktopExit(installed, installed, true, post, running, () => false, () => 0));
        Assert(forced == 2, "An unconfirmed exit cannot be retried or ignored");
    }

    private static int Main()
    {
        Equal(0, DownloadLauncher.SelectExisting(V("0.48.0"), null, null));
        Equal(0, DownloadLauncher.SelectExisting(V("0.48.0"), V("0.47.0"), null));
        Equal(1, DownloadLauncher.SelectExisting(V("0.48.0"), V("0.48.0"), null));
        Equal(1, DownloadLauncher.SelectExisting(V("0.48.0"), V("0.49.0"), null));
        Equal(1, DownloadLauncher.SelectExisting(V("0.9.0"), V("0.10.0"), null));
        Equal(2, DownloadLauncher.SelectExisting(V("0.48.0"), null, V("0.48.0")));
        Equal(2, DownloadLauncher.SelectExisting(V("0.48.0"), V("0.48.0"), V("0.49.0")));
        Equal(1, DownloadLauncher.SelectExisting(V("0.48.0"), V("0.49.0"), V("0.48.0")));
        foreach (string value in new string[] { "", "0.48", "0.48.0.1", "0.48.0-dev", "invalid" })
        {
            try { V(value); throw new Exception("Accepted invalid version"); }
            catch (InvalidDataException) { }
        }
        if (DownloadLauncher.Quote(@"C:\Path With Spaces\") != "\"C:\\Path With Spaces\\\\\"")
            throw new Exception("Incorrect Windows argument quoting");
        TestInspectDirectory();
        TestDecideAction();
        TestUpdateShutdown();
        Console.WriteLine("Launcher policy tests passed.");
        return 0;
    }
}
