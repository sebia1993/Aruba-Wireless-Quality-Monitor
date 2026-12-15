# AWQM AP Stability v2.1 recovery ledger

## T-00: rebuild baseline (2026-12-15 KST)

- This is a reconstruction and not the missing `37cce0f` tree. The release comparison point is public v1.0.41 `4c331e3bedb46bca93bf2740571cbd274719c9ba`; the development baseline is observed main `9bb9b1a1e6a2caf7b3eb3fc760b6427d28e2a73c`. No remote or production writes. The exact 579-line v2.1 specification was recovered from the owner attachment (SHA-256 `0ae0c1fd671ea117bfb45cbd3814f82a1e54ab86f32df350366d40ed5f96a6bc` for the reconstructed text copy).
- Current main differs from the stable tag across 107 files. In particular, keep the changed engine, worker, storage and rollback handling; do not transplant an older whole file. Current main already includes `ap_stability.py` dashboard AP inventory/availability/idle views, `service_ap_scope.py` WIPS/service AP filters, `counter_epoch.py` and `hang_roles.py` role and counter safeguards. These are reusable inputs and regressions, not evidence that the separate v2.1 lineage and retention ledger exists.
- T-01 starts with `aos8.py` and `cli_tables.py`: verify DB and Active separately using synthetic fixtures; protect blank columns, source command identity and partial counts. Do not change runtime consumers until their typed boundary is validated.
- T-02: review the supported schema and write-owner hooks in `storage.py` and preserve the current company's rollback contract. T-03: compare both Desktop and Service; protect verified owner/peer transitions and treat missing, stale, conflicted or CPU-protected input as unknown. Leave physical time precision provisional without independent evidence. Use only approved existing read-only collection contracts; no real device work.
- Synthetic Linux baseline: 90 tests ran, 88 passed and two skipped with no failures. Modules: test_aos8, test_cli_tables, test_aos810_observation, test_ap_stability, test_service_ap_scope, test_counter_epoch, test_ap_owner_transition, test_hang_roles, test_hang_role_scope, test_collection_owner, test_data_rollback. Windows full qualification for this v2.1 work has not run.

## T-01 partial: source-specific AP status and uptime
- Verified parent `932bccf`; two synthetic tests first failed for absent source-specific fields. Additive parser fields keep database status and flags distinct from Active roles, flags, and comparative uptime. Unmeasured durations stay null and malformed split digits are rejected. Existing counted-table and identity checks are unchanged.
- Focused Linux suite: 92 total, 90 pass and 2 Windows-only skips. No runtime collection, live payload, remote write, or Windows validation.
- T-01 remains open: finish fixture-manifest and multiple-legend/command-count evidence, plus A17 scope separation; A07/A08 transition decisions belong to the later detector wiring.

## T-01 parser gate verified
- Command manifest fixtures exercise Database-long and Active-details with separate, deliberately overlapping flag tokens, multiple legend sections, blank fields, and distinct counted footers. Missing/mismatched totals cannot produce a complete batch. Existing layout and mandatory-column tests remain enabled.
- Synthetic AP scope checks cover known AP-505 inventory, AM-only, mixed service/AM and unknown observations. Unknown cannot serve as a positive service or AM indication. Duration-to-incident inference for A07/A08 and final AP monitoring scope remain downstream, not claimed here.
- Linux targeted: 94 run, 92 passed, 2 Windows-only skipped, no failures; exact test command and evidence in the recovery checkpoint. No real response capture, Windows CI or remote write.

## T-02 design delta before migration

The recovered 4e6b7b504fa4c62c5c44b299aac99eee8bcd0a08 tree passed 92/94 focused macOS tests (two Windows skips). Nine rollback errors on the first attempt came from the macOS temporary directory symlink. Re-running with a real directory as TMPDIR passed without changing the reparse-point guard. Integrated 8460323222ba520bfcf7f7b16e47da00cd9d93df (v1.0.42 release request, including shutdown and legacy interval fixes) at 7fb5111b216e2a79db84875c356de9778dc2af6a.

| Boundary | Existing behavior | v2.1 decision |
|---|---|---|
| Writer | Store serializes core.db, user_version 1. Desktop has separate _ReadStore and leased _LocalStore. | Use the leased writer, independent metadata version and indexed AP ledgers. A read never migrates. Check a SQLite copy before migration. |
| Backup | verified_backup includes core.db. restore_new checks manifest, integrity and RF relationships. | Verify the manifest and exact protected snapshot rows before each AP purge. Use synthetic copies for migration and restore tests. |
| Retention | RF, raw history, archives and CL02 have distinct permissions. | Independent default-off 90/30 day policy, admin preview and consent, bounded transactions with an interruption journal. Never reuse RF authorization. |
| Collection | v1.0.42 has 60/120s cadence changes. Both modes already maintain per-command results. | Require verified MD and explicit peer scope and skew. Expire evidence against the actual schedule. Do not infer support for uptime semantics. |

T-02 / FR-05 / B06 B10 C06–10 storage checkpoint. Six tests first failed on missing Store.stability. Added the leased ledger and explicit retention policy. A seventh case covers storage failure and interruption. On macOS, PYTHONPATH=tests:. python -m unittest -v test_ap_stability_store test_retention test_maintenance test_data_rollback test_db_integrity_startup passed all 38 using synthetic data. The role-authorized UI path and OFF cancellation of downstream jobs are checked at integration. Field data untouched.

### Independent storage review

On e515ea5e5cfa0c32a4cea05e1679054f889c1ebb, a separate reviewer reproduced deletion of expired parents referenced by newer evidence, a held event, a recurrence family or a watermark. A split job batch also stopped on its own expiry marker. Retention now propagates references before pruning, checks for new references between batches and verifies the exact original receipt behind a marker. Synthetic one-row batches completed 4/4 and the held families and sources survived. The unit cases are in test_ap_stability_store. The feature's activation timestamp also prevents joining measurements across OFF.

## T-03 to T-07 integrated checkpoint

- AF-01–09, FR-01–04, A01–A20, B01–02, B08–09, C01. The first adapter replay lacked the service classification timestamp across DOWN and lost R2. Preserve classification separately and evaluate the two command outcomes on the shared Engine pulse. Separate clocks, roles, physical identity and previously verified membership limit scoring. An independent replay also detected ambiguous active rows, concurrent same-site claims, peer WIPS or maintenance, removed scope and clock discontinuities. Regressions exercise all of these and unbound peer MACs. No additional SSH was requested.
- AF-10–12, FR-06–07, NFR-01, B03–05, C02–05. Three negative controls caught substring AAC matching, D07 without a measured error count, and loss of a simultaneous risk during warning recovery. Exact role tokens, optional counters and post-commit notice validation fixed the cases. The provider for new detailed commands exists only in synthetic tests. Production receives field approval holds and can reuse validated D07 records. Tray acceptance records queue handoff only.
- The integrated macOS run passed 96/96 with PYTHONPATH=tests:. python -m unittest -v test_ap_stability_detector test_ap_stability_runtime test_ap_stability_actions test_ap_availability_api test_ap_stability_store test_ap_stability test_launcher_info test_data_rollback test_desktop_alerts. Development runs used the working tree, including API tests pending the next checkpoint. Final immutable qualification is recorded separately.

## T-08 and T-09

At 68a137bcd3bcb62befa4bfe3ca3c514183bc94f8 plus the web changes, 88 tests passed across test_ap_availability_api, test_ap_stability_{runtime,store,actions,detector}, test_ap_stability and test_windows_runtime. The new API initially failed import. A dedicated authenticated route now reads committed ledgers, checks role, target, revision and idempotency, and escapes checklist exports. AF-06/09–11 and FR-05/06/08, B05/07/09 and C01/02/06/09 are exercised from the existing overview, AP, incident, diagnostic and settings views. Kept UI 3's navigation hierarchy.

The isolated Chromium script tools.ap_availability_validation passed with desktop, service operator and admin at 1366×768 and 1920×1080 using dark/light profiles. It exercises a delayed response, the NOC view, role restrictions, settings preview and persistence, checklists and zero desktop device requests. The full Windows job includes this new script alongside the existing soak and ten-browser checks.

## Candidate review after 563c891

- B07/B09. A second operator replay exposed cross-controller notices, truncation before filtering, a literal IP in a scope name and a focus shortcut for an unresolved RF identity. Filter before limiting, redact address-like labels and require current site, physical identity and controller to match. A notice with no recorded controller is visible only in the unfiltered list. Verified with the API regression and three synthetic Chromium profiles.
- A06/B06. Two failing runtime checks reproduced a continuous DOWN turning UNKNOWN before day seven and reuse of a cached UP across disk protection. Preserve service eligibility only across uninterrupted verified DOWN for the same owner, model and epoch. Invalidate the last assessment on storage recovery before admitting a fresh baseline. Replayed 1,009 consecutive 10-minute observations, a missing interval and a cached frame on disk recovery.
- Local macOS synthetic run passed 92/92 via python -m unittest -v test_ap_stability_runtime test_ap_stability_detector test_ap_stability_actions test_ap_availability_api test_ap_stability_store test_ap_stability test_windows_runtime. The final full qualification and installer receipts belong to the exact candidate and merge revisions. Field, native tray and extended on-site operation remain unverified.

## B07 compact screen follow-up

On 6621808595d0c85dcf21892b26cc1f4a8986ea8d, 2,173 macOS unit tests completed with 46 skips. A subsequent Chromium click after export timed out. Six diagnostic replays clicked successfully through automatic scrolling, but a first-row visibility assertion reproduced viewport ratio 0 on 1366×768. Jump to the list after adding the rows and give the AP action enough room to read. The unchanged download and real click tests plus the new 95% viewport assertion passed four consecutive runs of python -m tools.ap_availability_validation with three profiles each. API and package tests passed 19/19. Supersede that revision and repeat the complete qualification.

## B07 service clock follow-up

Windows run 49453763109 at 8136687a039742a8b77208fcbb2866f69926cdf3 stopped in the operator filter test before the two stress steps. The test inserted a wall-clock observation into a view frozen before fixture creation. Simulating a two-second startup delay on macOS reproduced the empty UP list with one R2 item and one UNKNOWN. Use the view clock for synthetic input, check UP before switching filters, verify both HTTP responses and check the final row after the late DOWN response. Preserve production freshness rules. The delayed Chromium run and 29 API, packaging and release policy tests passed locally. The Windows unit step alone took nearly twelve minutes before timed collection and packaging. Allow 30 minutes for the build job without changing its runner, required steps or pass criteria. Repeat all six jobs on the next revision.
