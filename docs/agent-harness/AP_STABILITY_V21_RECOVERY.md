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
