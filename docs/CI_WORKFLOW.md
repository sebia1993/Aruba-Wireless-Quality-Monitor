# CI/CD lanes — development and qualification

## Current Windows candidate gate

Use the [full workflow](../.github/workflows/windows-build.yml) at the intended candidate commit. Record its full SHA before dispatch. For feature branches such as `feature/awqm-agent-harness` or `feature/routine-raw-viewer`, publish the authorized candidate branch and dispatch `windows-build.yml` with that branch as the ref. The push trigger covers only `develop/awqm-foundation`, `release/awqm-0.44.0` and `feature/unified-launcher`. On those refs the full build and browser jobs also require `[awqm-full]` in the head commit message; that marker alone cannot trigger this workflow on other branches.

For explicit pre-release publication from `feature/routine-raw-viewer`, [qualified-release.yml](../.github/workflows/qualified-release.yml) allows `workflow_dispatch` only (general pushes to `feature/routine-raw-viewer` do not trigger release publication). The workflow enforces exact branch/ref match, 40-character source SHA lineage, `VERSION.txt` match (`vX.Y.Z`), all six required jobs passing in the same run attempt, single `AWQM.exe` artifact SHA-256 verification, draft-and-public SHA-256 checks, and `draft=false`, `prerelease=true`, `make_latest=false`.

| Job | Evidence for the candidate |
|---|---|
| `windows` | Unit counts and skips, synthetic capacity and timing, packaged runtime, installer and candidate receipt |
| `standard-user-launch` | Default launch and upgrade from the pinned baselines (`v0.47.0` and `v1.0.13`) under a disposable standard-user profile |
| `installed-app` | Installed desktop UI and loopback collection, including writes to the synthetic SQLite database |
| `service-lifecycle` | Service registration, restart, upgrade and rollback on the hosted Windows runner |
| `dependency-audit` | Exact candidate dependency inventory and advisory check |
| `browser-ui` | Real browser interactions, replay and active collection under synthetic load |

For the selected run, inspect `gh run view $runId --json headBranch,headSha,status,conclusion,jobs,url`. Require the intended branch and SHA, a completed successful run and success for each of the six named jobs. Bind receipts to the **same run** using [candidate preparation](VALIDATION.md); record the run URL, source SHA, unit count/skip reason and artifact digests in the handoff. A partial SCM rerun or an earlier run at the base SHA covers only its recorded scope. Field Windows 11/WLC/AAA and 72-hour acceptance belong to the user. Publication requires separate authorization. [Current handoff](agent-harness/HANDOFF.md)

## Historical foundation and portable branch procedures

For the unified Windows distribution updated in v0.48, the full Windows workflow builds and validates one public `AWQM.exe`. It also produces the internal service archive for the protected update and rollback procedure. The [installation guide](../README.md) covers operator setup. The foundation and portable development branches retain the following validation lanes.

Ordinary development pushes use quick, change-aware Windows source checks:
runtime dependencies, compile check, explicit leaf test groups, baseline
and launcher help. Unknown changes, requirements, broad/shared modules or
missing/untrusted diff ranges fall back to all unit tests. Portable sync
merges use the verified foundation second parent as diff baseline; portable
launcher tests always run. Quick checks are not release qualification.

The independent browser workflow runs on relevant foundation web changes
with its own concurrency group. It does not build EXEs or audit build
dependencies. Use it to diagnose login, CSV, rendering and WSS regressions.
Portable syncs do not repeat this browser job automatically; the portable
candidate must still pass the complete browser gate itself.

Full Windows qualification is opt-in per branch: include `[awqm-full]`
in the head commit message, or use workflow_dispatch when available.
GitHub manual dispatch requires the workflow to exist on the default
branch; before that, the explicit push marker is the reliable entry point.
The full gate preserves all unit tests, capacity, HTTPS/WSS, history,
SQLite lifecycle, frozen executable and package verification, exact build
dependency audit, and actual Chromium tests. Full runs use a SHA-specific
concurrency group and are not cancelled by a later development commit.
Quick/browser jobs supersede obsolete quick/browser runs only.

On the portable branch, `[publish-awqm-portable]` still explicitly invokes
the complete candidate workflow and can publish a development prerelease
only after Windows, exact dependency audit and Chromium jobs all succeed
on that exact commit. It is not an approved production release. Do not
use the publication marker without authorization. No full gate is replaced
by a fast check or by a passing result from another commit.

Recommended cycle: batch core changes on foundation, run quick/browser
checks as appropriate, integrate once into portable, then explicitly run
full candidate qualification. Record distinct outcomes for source checks,
build, browser, dependency audit and remaining field qualification.

The corrected selector at 084b41a passed the [quick checks](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/45532402766).
Both Chromium viewports saved a native CSV identical to the independently
verified HTTPS response in the [browser run](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/45532402678).

## Windows service lifecycle

The full folder-package workflow installs the frozen service under a temporary, dedicated local account on a disposable GitHub-hosted Windows Server runner. The fixture configures a synthetic controller and suspends its collection before startup. The service must decrypt its own DPAPI credential and publish a running heartbeat with collection paused. The job exercises the SCM failure-recovery policy, upgrades from a separately built v0.42.0 baseline, and restores the previous installation after a candidate start. The artifact records each verified phase and the candidate ZIP digest. Reboot on the target Windows 11 edition, field collection and the long run remain separate qualification steps.

### Windows 11 first-launch release check

Run the following from a verification environment with Python 3.12+ and pywin32 on a clean, non-elevated Windows 11 profile. The check opens the installer without arguments on an isolated desktop, observes the dashboard window and browser request, checks live device settings with no inventory, relaunches from Start and the same downloaded EXE, verifies unchanged program files and duplicate-window restoration, closes the app and removes its test installation. Retain the JSON result with the tested installer's digest. GitHub's Windows Server job separately checks current-user installation, the Start menu entry and removal. Non-elevated Windows 11 relaunch evidence is required; a hosted elevated runner skips the no-argument relaunch. Every build runs version-selection policy tests.

```powershell
python tools/windows11_installer_validation.py .\AWQM.exe --sha256 $expectedHash --output .\first-launch-result
```

The check also opens the dashboard from the Windows desktop shortcut, checks that the download leaves a single shortcut, and verifies its removal on uninstall. For the owner's v0.50.7 upgrade check, put the approved candidate and published baseline in separate directories and use a fresh output directory. Set `$expectedHash` to the candidate artifact's verified SHA-256. The validator checks the published baseline against `9346451424593f500375c6639236c770b14c4bdf0f1b2771dd38426f4bae39fa` and records both digests in `result.json`. [v0.50.7 release](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v0.50.7)

```powershell
python tools/windows11_installer_validation.py .\candidate\AWQM.exe --sha256 $expectedHash --upgrade-from-v0507 .\v0.50.7\AWQM.exe --output .\upgrade-from-v0507-result
```

Use one baseline per trial. The earlier switches from `--upgrade-from-v0501` through `--upgrade-from-v0506` remain available.

For a desktop device-settings release, add `--device-settings` to that command. Use a test host with TCP port 22 free on loopback and the runtime test requirements installed. Two loopback controllers exercise first-use key registration, shared-account testing and authentication-failure handling, AP/Radio/BSS results, refresh, stop and profile relaunch. A replacement SSH key must be rejected before the server receives a login. The fixture redirects the application's per-user storage to a temporary directory and uses synthetic credentials.


### Web-first desktop candidate

The full workflow includes an actual Chromium local-settings test (desktop/mobile viewports, registration/test/monitor, shared credentials, stop/delete and persisted interval). The installed application is tested against two loopback SSH fixtures using the protected local web API, including no-browser-polling refresh, persistent host-key mismatch rejection before authentication, and no plaintext password persistence. An explicit desktop Quit command replaces WM_CLOSE in validation because window close hides to the tray. This is synthetic CI evidence, not corporate WLC or Windows 11 field qualification.

### Standard-user hosted launch gate

The full Windows workflow also runs the actual public EXE from a disposable, non-administrative local account on a hosted Windows Server runner. It checks the loaded user profile and token, first no-argument installation, unchanged installed executable and version marker on repeated launches, restored visibility of the same HWND/PID, Start menu launch and removal. Evidence is tied to the actual download file SHA-256 and records the Windows product type and build. This is an additional CI gate, not the native Windows 11 trial. The fixture refuses to create accounts on non-hosted machines.

The hosted standard-user fixture explicitly initializes shell folders for the fresh account, then installs the exact candidate, checks repeat launch and uninstalls. A second phase installs the pinned official v0.47.0 setup (SHA-256 verified), seeds its v0.47 schema using synthetic user-scope DPAPI, upgrades with the candidate and verifies the actual browser API and preserved device addresses and SSH trust without sharing old per-device passwords, including after uninstall. Native Windows 11 validation remains distinct.
