# Synthetic full-capacity / real elapsed-time validation

The [current follow-up report](FOLLOWUP_DEVELOPMENT_REPORT_KO.md) lists the verified scope and remaining acceptance gates. Run `python tests/t04_evidence.py` from the candidate checkout for individual labelled decisions. From the isolated browser environment with Chrome and Microsoft Edge installed, run `python -m tools.browser_validation --output <new-directory> --display-channels chrome msedge` for the display matrix. The JSON records actual browser zoom, emulated display scale, CSS viewport and browser build.

## Prepare the candidate source on a developer PC

Select the authorized candidate run using the [current Windows gate](CI_WORKFLOW.md). Check its full `headSha` against `candidate.source_sha` before using any of its artifacts. [Current harness handoff](agent-harness/HANDOFF.md)

Download `AWQM-candidate-evidence`, `AWQM-Windows-dev-x64` and `AWQM-unified-installer` from the same candidate run. Place `candidate.json`, `build-sbom.cdx.json`, `BUILD-DEPENDENCIES.txt`, `native-runtime.json` and the installer `AWQM.exe` together in a new evidence directory. Use this installer for Windows installation checks. The Git checkout supplies the synthetic validators.

The PowerShell example uses new directories for the source, private interpreter and isolated virtual environment. Start on a developer PC with Windows x64 CPython 3.14.10. Preparation verifies the vendor SQLite download and installs the recorded dependency versions. Run subsequent trials in this PowerShell session. For offline use, retain the prepared directories at the same absolute paths.

```powershell
$evidence = 'D:\AWQM-Validation\evidence'
$candidate = Get-Content -Raw -ErrorAction Stop (Join-Path $evidence 'candidate.json') | ConvertFrom-Json
$pins = Join-Path $evidence 'BUILD-DEPENDENCIES.txt'
if ($candidate.source_sha -cnotmatch '^[0-9a-f]{40}$') { throw 'Missing candidate source SHA' }
$digests = @{
    'AWQM.exe' = $candidate.installer_sha256
    'BUILD-DEPENDENCIES.txt' = $candidate.build_dependencies_sha256
    'native-runtime.json' = $candidate.native_runtime_sha256
    'build-sbom.cdx.json' = $candidate.build_sbom_sha256
}
foreach ($name in $digests.Keys) {
    $actual = (Get-FileHash -LiteralPath (Join-Path $evidence $name) -Algorithm SHA256 -ErrorAction Stop).Hash
    if ($digests[$name] -notmatch '^[0-9a-fA-F]{64}$' -or $actual -ine $digests[$name]) { throw "Hash mismatch for $name" }
}
$sourceDirectory = 'D:\AWQM-Validation\src'
if (Test-Path -LiteralPath $sourceDirectory) { throw 'Choose a new candidate source directory' }
git clone --no-checkout https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor.git $sourceDirectory
if ($LASTEXITCODE) { throw 'Fresh checkout required' }
Set-Location -LiteralPath $sourceDirectory
git cat-file -e "$($candidate.source_sha)^{commit}" 2>$null
if ($LASTEXITCODE) {
    git fetch --no-tags origin $candidate.source_sha
    if ($LASTEXITCODE) { throw 'Candidate commit unavailable; recover the exact source before testing' }
}
git checkout --detach $candidate.source_sha
if ($LASTEXITCODE -or (git rev-parse HEAD) -cne $candidate.source_sha) { throw 'Candidate source mismatch' }
py -3.14 -I tools/windows_runtime.py prepare D:\AWQM-Validation\private-python
if ($LASTEXITCODE) { throw 'Pinned x64 Python and SQLite required' }
$venv = 'D:\AWQM-Validation\candidate-venv'
if (Test-Path -LiteralPath $venv) { throw 'Choose a new virtual environment directory' }
& 'D:\AWQM-Validation\private-python\python.exe' -I -m venv $venv
if ($LASTEXITCODE) { throw 'Could not create isolated candidate environment' }
$env:PYTHONPATH = $null
$env:PYTHONHOME = $null
$env:PYTHONNOUSERSITE = '1'
$env:PATH = "$venv\Scripts;$env:PATH"
python -I -m pip --isolated install --no-deps -r $pins
if ($LASTEXITCODE) { throw 'Candidate dependency installation failed' }
python -m pip check
if ($LASTEXITCODE) { throw 'Inconsistent dependencies' }
$installed = @(python -m pip freeze)
if ($LASTEXITCODE) { throw 'Could not read installed versions' }
if (Compare-Object @(Get-Content -LiteralPath $pins | Sort-Object) @($installed | Sort-Object)) { throw 'Installed inventory differs from candidate' }
$runtimeText = python launcher.py --runtime-info
if ($LASTEXITCODE) { throw 'Native runtime inspection failed' }
$runtime = $runtimeText | ConvertFrom-Json
$expected = Get-Content -Raw (Join-Path $evidence 'native-runtime.json') | ConvertFrom-Json
foreach ($component in 'python','sqlite','openssl','cryptography_openssl') {
    if (!$expected.$component -or $runtime.$component -cne $expected.$component) { throw "Native runtime mismatch for $component" }
}
python -m tools.scale_validation --help
```

Keep the verified receipt beside the result JSON and record the SHA from `git rev-parse HEAD`. Each trial requires a fresh output path. Observe the 100 GB minimum for soak and 150 GB minimum for retained-full. Full retained generation also requires more than 20% of the disk and 20 GB free throughout generation. Last measured dataset size was about 43 GB.

The approved capacity is 4 WLCs, 2,000 APs, 4,000 Radios and 20,000 clients. The capacity harness synthesizes documentation-shaped CLI responses and drives real ControllerWorker, Engine, merge, Store and read-model paths without SSH or live data. It uses a controlled poll clock to complete the first collection cycle; elapsed performance durations are real. Ten concurrent in-process read clients issue 50 requests. It does not measure browser rendering, authenticated HTTPS load, real WLC latency, or Windows Service lifecycle.

Run a full capacity cycle in a NEW output directory:
```powershell
python -m tools.scale_validation capacity --output C:\AWQM-Validation\capacity-01
```
The Windows development artifact contains `capacity-result.json`. The distinct real-time cadence trial runs three 60-second slots per Radio on four workers offset by 0/15/30/45 seconds, with 2,000 APs, 4,000 Radios, 20,000 clients and 100 high-utilization APs. Run `python -m tools.scale_validation cadence --output D:\AWQM-Validation\cadence-01`. `cadence-result.json` records on-time durable observations over all 12,000 planned slots, missing/late counts and the P95 delay per WLC collection batch. The observation clock has one-second precision, so the delay is a conservative upper bound. The browser load trial below measures ten authenticated users separately.

## User-owned 72-hour continuous-operation validation

Scope update (2026-11-25): the owner will perform this test separately. The
developer need not execute or wait for the 72-hour trial to finish development.
Keep the validation utility and acceptance criteria available; never record the
trial as passed without actual results. This does not transfer other developer
integration, security, performance or Windows service lifecycle tests.

Use a dedicated Windows 11 x64 client PC with at least 100 GB free. From the prepared source checkout, run the following in PowerShell with the private interpreter. Choose a new output directory for each attempt. The four synthetic workers exercise SQLite persistence, maintenance and 60-second target scheduling without device credentials. Keep the machine awake and the process running for 72 real hours. Schedule the Windows restart trial at a different time.
```powershell
python -m tools.scale_validation soak --output D:\AWQM-Validation\soak-01
```
The harness updates `D:\AWQM-Validation\soak-01\soak-result.json` during the run. Inspect it locally with `Get-Content -Raw -LiteralPath D:\AWQM-Validation\soak-01\soak-result.json | ConvertFrom-Json`. For acceptance, the final `state` must be `passed`. Both `elapsed_seconds` and `wall_elapsed_seconds` must reach 259,200, with at least 4,300 checks, zero `missed_checks`, `max_read_model_seconds` at most 2, and `failure` null. Each coverage check expects four coherent controllers, 4,000 mapped Radios and 20,000 active clients. The harness also checks the published inventory count and rejects clock/execution gaps, storage errors and failed maintenance.

Starting with v0.44, a coverage miss or a read over two seconds produces an immediate failed result. The report includes the counts from the latest measurement. Every restart begins a new 72-hour trial.

Keep the result JSON, tested source SHA, candidate receipt and verified EXE SHA-256 with the owner's local acceptance record. Retain the working database and backups locally. Preserve a `failed` or `incomplete` result with its `failure` value. A `running` record left by a terminated process, or a missing result, leaves the trial unqualified. A retry starts in a new directory.

The target-PC service restart has a separate [Windows 11 reboot procedure](WINDOWS_SERVICE.md#windows-11-reboot-qualification). The owner separately verifies corporate WLC CLI permissions, AAA and Airtime.

## Actual loopback TLS/WSS capacity (v0.29)

Run `python -m tools.scale_validation https --output C:\\AWQM-Validation\\https-01` in a new synthetic destination. It runs a full fixture ingestion, starts only a 127.0.0.1 TLS listener with a temporary generated certificate and synthetic local verifier, opens ten distinct authenticated WSS connections, and issues 50 concurrent HTTPS dashboard/search requests while measuring real notification fanout. It tests duplicate and eleventh WSS admission rejection, cross-origin rejection, logout revocation, and response coverage/identity masking. HTTPS P95 <=2s and all ten WSS notification deliveries <=2s are the gate. Only the result JSON is included in the CI artifact. No test private key, raw database, tokens or credentials are exported. These numbers exclude browser rendering, enterprise AAA and real WLC delays. Actual browser, full retained DB, Windows SCM, and 72-hour qualification remain separate.


## Retained-history benchmark (v0.30)

The approved sizing model is 40,320,000 raw observations (7 days), 34,560,000 5-minute rows (30 days), and 35,040,000 hourly rows (365 days), for 109,920,000 historical rows with 4,000 Radios and one configuration epoch per bucket. The isolated generator materializes the real SQLite schemas and indexes with invented values; it bypasses the live ingestion and aggregate computation paths deliberately. Current latest rows use the real Store writer. The read benchmark calls the production diagnostic history read model and serializes the response to JSON. Five AP/Radio selections per resolution, exact cardinality/time/value/provenance checks, raw 24h P95 <=3s, 30d 5m and 365d hourly P95 <=5s.

CI runs 32 Radios (879,360 historical rows) over the full date windows. It is explicitly a representative smaller-cardinality read test. Full-cardinality execution is separate:

```powershell
python -m tools.scale_validation retained-full --output D:\AWQM-Validation\retained-full-01
```
Use a dedicated fixed local test drive, a nonexistent output directory, and at least 150 GB free. Actual storage can be tens of GB or more; reserve checks may stop generation. The harness does not remove or overwrite any existing data, and leaves its own synthetic data for inspection. Remove it manually only after reviewing the result. The result contains row counts, data bytes, generation time and measured per-query timing. It is not a cold-cache claim, concurrent writer stress, full ingestion/aggregation or backup/retention validation. A representative pass does not satisfy the full-scale read gate. Windows service lifecycle, browser rendering, security and 72-hour soak remain separate.


### Full retained result on Windows 11

On 2026-11-25, the v0.43.0-dev folder executable (commit `6738aa0`, SQLite 3.54.1) completed the full synthetic read trial with exit code 0. It generated 109,920,000 historical rows for 4,000 Radios in 1,331.434259 seconds. Data files occupied 42,933,936,128 bytes. Each P95 covers five distinct Radio queries including JSON serialization.

| History read | Historical rows in database | P95 | Limit |
| --- | ---: | ---: | ---: |
| Raw, 24 hours | 40,320,000 | 0.038439 s | 3 s |
| 5-minute buckets, 30 days | 34,560,000 | 1.635264 s | 5 s |
| Hourly buckets, 365 days | 35,040,000 | 0.359088 s | 5 s |

A read-only inspection confirmed 365 completed historical manifest entries and the Radio/time index on every aggregate partition. The current-day seed added 4,000 separate rows. The original `retained-result.json` SHA-256 is `7297d8a75699c3b9e1dacfe65292f3dd0205a2dfe3583ad886a852c2982b0436`. [Tested folder build](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/45543587413)

## SSH dependency regression (v0.32)

Run python -m tools.ssh_validation. Generates temporary in-memory 2048-bit
fixture RSA keys, starts ephemeral 127.0.0.1 servers, and performs actual
SSH handshake/authentication, a single read-only fixture CLI, auth-only
verification, wrong-password rejection and changed/missing key rejection.
No production SSH or AAA, no external network and no actual site data.
Both the unit suite and frozen executable run this test in Windows CI.
No real-controller compatibility claim. 72-hour execution remains user-owned.

## Representative actual SQLite lifecycle trial (v0.38)

Run `python -m tools.scale_validation lifecycle --output C:\\AWQM-Validation\\lifecycle-01` in a NEW isolated destination. CI uses 32 invented Radios and 120 minute cycles (3,840 rows) through the actual Store writer, deliberately interrupts one cycle after staging, reopens the Store and verifies recovered receipts and identical replay. It rebuilds both closed-day aggregate resolutions, checks every Radio's exact time/value/coverage, creates and checks a full raw+aggregate backup, restores into a separate directory, tests approved/unapproved retirement and verifies both surviving aggregate series and unchanged source data. Reports real per-cycle P95, aggregation, backup and restore seconds. The synthetic files remain in the new destination; only result JSON is packaged by CI. This is a correctness trial, not a full day/4,000-Radio writer or 109.92-million-row retained benchmark, concurrent writer, production recovery, browser, real-device, SCM or 72-hour qualification.

## Actual browser UI trial

The separate CI job installs `requirements-browser.txt` and Chromium. Run `python -m tools.browser_validation --output browser-validation` in the isolated browser test environment. The fixture uses a 102-Radio Store, the diagnostic HTTPS endpoint and synthetic accounts. At 1440×900 (light) and 390×844 (dark) it exercises login, cross-menu search, pagination, Radio history, a native CSV download, WebSocket publication, role boundaries, revocation and logout. Search covers authorized Radios/APs, incidents and approved client observations. The fixture opens and reloads a client detail page and checks masking. It records the results in `browser-result.json`. The separate concurrent browser trial below measures full-inventory render time.

## Native form regression (v0.40)

Initial v0.39 Chromium jobs failed before the dashboard at native login.
The no-referrer document policy conflicts with the strict Origin check for
navigation POSTs (WHATWG Fetch Origin serialization). Both HTTPS interfaces
now use same-origin for HTML only. The browser trial observes native login and
logout POST status/Origin (no header or cookie dump), and HTTP regression tests
reject null/foreign/missing Origin. Repeat browser CI is required; no production
authentication claim.

### Native CSV download isolation

v0.40 browser login succeeds with HTTP 303 and the real same-origin Origin. The native CSV download was canceled in Chromium. The next fixture revision uses a process-local exception for the generated certificate SPKI only, leaves approved HTTPS requests unintercepted, and independently verifies the exact certificate, response status, content headers, CSV content and masking before clicking the real download link. The saved file must match the verified endpoint bytes. No blanket TLS bypass, OS certificate-store change, mocked download or production application change. Repeat browser CI required.

The repeat [browser run for 084b41a](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/45532402678) passed on both viewports, including a 381-byte native CSV that matched the HTTPS response.

The v0.41 browser fixture also opens the Radio history and incident detail in separate tabs, reloads the Radio detail, exports history and returns to the inventory. The URL fragment contains only the opaque Radio token or incident ID. Radio tokens are scoped to the service instance.

### Concurrent Chromium dashboard

Full candidate CI runs `python -m tools.browser_load_validation --active-collection --output browser-load-validation` with the browser dependencies. Ten synthetic operators open isolated Chromium sessions against the loopback HTTPS service. The baseline measures 50 searches and renders over 4,000 Radios. The active phase runs two standard collection cycles while those users continue to read. It compares Radio CLI receipt times with SQLite timestamps, measures notification and visible update delays, and checks administrator access denial and session revocation. The timing limits are two seconds for render P95 and notification delivery. The JSON records the browser version, platform, counts and timings. This phase uses synchronized WLC starts. The cadence trial uses staggered starts. Enterprise AAA and full retained history have separate acceptance criteria.
