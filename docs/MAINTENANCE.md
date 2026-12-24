# v0.8.0-dev maintenance

Fixture-engine schedules a closed KST day aggregate rebuild (at most one per
pass, 300-second cooldown), daily core backup, weekly core plus aggregates
backup. Backups use SQLite Online Backup, quick_check and SHA-256 manifest,
and atomic staging to a new destination. Raw backup is optional. Client/job
history, credentials and complete incident evidence are not included.
Low disk space defers maintenance. Raw data is not automatically deleted.
The fixture engine's directories are temporary; actual persistent maintenance
schedule and disk dispatch protection require service integration.

Internal `verified_backup`, `verify`, `restore_new` APIs never overwrite a
database. Restore copies only approved SQLite filenames after checksum and
integrity verification. Use only a trusted, ACL-protected backup: checksums
detect accidental corruption, not authenticity against a malicious writer.
If raw partitions are absent, affected days are retired to prevent unsafe
reconstruction from late rows. A core-only restore may block writes for
the current day; this is a conservative recovery candidate, not a
production restore workflow. Raw data, jobs, and client history are not
guaranteed recoverable. RPO/RTO and load impact remain unmeasured.

## v0.17.0-dev retention and audit backup

The protected local config/retention.json must be absent (disabled), exactly {"version":1,"enabled":false}, or exactly {"version":1,"enabled":true,"authorized":true,"policy":"balanced-7-30-365-v1"}. This opt-in schedules one bounded daily retention pass. Raw days older than seven completed KST days can be deleted only if the actual two aggregates, latest verified weekly aggregate backup (same manifest revision and count), and complete incident evidence in that backup are present. Open observed incident spans, legacy/orphan evidence, late data, missing/corrupt backups and incomplete aggregate counts defer deletion. At most seven raw days per pass. This safety policy can retain more than seven days.

5-minute (30 days) and hourly (365 days) rows are logically deleted only after raw retirement, bounded per pass. Closed incident evidence and reviews expire only after >=365 days from last observation/end/review, and if no overlapping retained raw day remains. Audit rows expire after 365 days in bounded batches. SQLite secure_delete is used for these deletes, but this is not a physical SSD erasure guarantee. Empty SQLite files, WAL/OS copies and prior backup archives may retain data; the balanced retention policy alone never expires backup archives. Scheduled archive expiration requires its own local authorization below.

New daily/weekly backups include an existing local web audit database by SQLite Online Backup, with checksums and explicit radio-core-audit manifest scope. Existing radio-core-only archives remain readable. Restored audit file is detached in the new restore directory; it is not automatically installed as the active service log. Config/credential/TLS restoration, backup location resilience, full update/rollback and large-scale maintenance latency remain outstanding. Never upload operational archives to GitHub.


## Scheduled backup archive expiration

The diagnostic service reads `config/archive-retention.json` at startup. An absent
file or exactly `{"version":1,"enabled":false}` disables archive expiration.
To enable it, an operator with access to the protected configuration chooses a
positive integer number of 24-hour days. For example, to retain archives for at
least 90 days, save this configuration and restart the service.

```json
{"version":1,"enabled":true,"authorized":true,"policy":"scheduled-archives-v1","days":90}
```

The service registers each new daily core or weekly aggregate backup created
while this policy is enabled. Earlier archives, manual copies, offline update
snapshots and unregistered directories are outside this policy. An interruption
between backup creation and registration leaves an unregistered copy. The
registration in core.db records the scheduler name, directory identity,
creation time, manifest digest and declared file checksums. Keep both the local
service state and backup directory ACL-protected.

At most once per day, maintenance considers one registered archive. Both its
scheduled time and its manifest creation time must be older than the selected
period. The current backup and the weekly backup referenced for raw retirement
are protected. Expiration requires a newer registered, checksum- and
SQLite-integrity-verified backup of the same type. The newest core and weekly
aggregate archives are retained even when both exceed the time limit.
Unrecognized files, hard links, symbolic links, junctions, other reparse points
and changed archives hold the candidate.

Maintenance records the pending operation in core.db before renaming the
archive within the backup directory. It deletes only the recorded files after
checking their hashes and removes the empty directory last. The next authorized
pass can finish an interrupted deletion. Disabling the policy pauses this
recovery. `data/maintenance.json` reports the selected archive and whether the
pass was idle, held or deleted a backup. Restore and update backups remain
separate from this rotation.

### Common Incident retirement review (read-only)

The protected retention pass records `common_parent_review` in its existing maintenance result. For distinct old candidate cohorts (at most the configured pass limit), it separately checks the validated terminal lifecycle and minimum age, absence of overlapping retained raw partitions for every member, and an exact complete cohort match against a verified local archive (prefer the latest core backup). The output contains only bounded outcome counts, a truncation flag and `retirement_authorized: false`. An age-and-backup match is not permission to delete: existing parent/member holds and all ordinary reference/deletion gates remain unchanged. A stale, missing or invalid archive cannot establish a match. Automatic parent creation and atomic cohort retirement remain pending.

### CL02 restore receipt validation

Before publishing a new diagnostic restore directory, AWQM checks every copied CL02 receipt using the same digest, version, time and aggregate partition contract as historical reads, including records older than the disclosure window. The scan streams at most 8,193 rows and rejects payloads over 16 KiB without projecting them; excess capacity, malformed schema or invalid evidence aborts the restore. Legacy cores without the table remain supported. It does not recreate a live comparison baseline, modify the source backup, repair, retire or delete historical receipts. Restored history still uses the existing 365-day disclosure bound. This is a logical validation step in addition to the existing manifest/checksum/SQLite checks, not authentication of an untrusted backup, long-term archive capacity qualification or automatic retention authorization.

### CL02 receipt capacity and backup review (read-only)

The existing authorized daily retention pass records `cl02_receipt_review`
in its maintenance result. It reports the bounded stored count and capacity,
the number outside both the observation and capture 365-day windows, and
outcome counts for at most the existing pass limit (default seven, at most
31) of the oldest eligible receipts. A truncation flag marks an incomplete
sample; repeated passes are not an exhaustive historical audit. Backup
comparison uses an already checksum/SQLite-verified core archive and exact
receipt tuples, not merely equal digests or counts. Missing, invalid,
oversized or unmatched evidence cannot establish a match. No identifiers or
payloads are returned. The review does not delete any receipt, alter archive
expiration, or authorize retirement; it does not establish raw-evidence
eligibility or complete 365-day storage capacity. Existing local
authorization, data protection and historical disclosure limits are unchanged.


## 핵심 관측 모드와 수동 백업

기본 구동은 핵심 명령과 읽기 전용 지표에 집중합니다. 주기적 장기 집계,
자동 삭제와 백업은 실행하지 않습니다. 디스크 상태 및 제한된 SQLite
체크포인트는 유지하고, 기존 DB·감사·백업 파일은 그대로 둡니다.
기본 이력·검색은 최근 30일이며, 기존 과거 기록의 조회 기능을 삭제하지
않습니다. 미수집과 정상 상태는 다릅니다.

의도적으로 관리자 또는 로컬 사용자가 보호된 설정 위치의
`config/runtime-scope.json`에 `{"version":1,"extended":true}`를 설정하면
재실행 후 기존 선택 수집 경로를 사용할 수 있습니다. 이 설정은 SSH 승인이나
수동 명령 권한을 대신하지 않으며 자동 장기 집계·삭제·백업을 켜지 않습니다.

필요할 때만 로컬 관리자 환경에서 수집과 앱을 종료하고, 기존
`verified_backup(store, new_destination, include_aggregates=False, include_raw=False)`
와 `verify(new_destination)`를 사용해 별도의 빈 백업 위치에 코어 DB 사본을
만들고 검사하세요. 감사 로그, 원시 파티션, 장기 집계까지 모두 포함되는
전체 백업은 아닙니다. 단순 파일 복사로 실행 중인 SQLite 원본을 덮어쓰지
마세요. 검증된 서비스용 오프라인 복구가 필요하면 기존
[업데이트 스냅샷 절차](UPDATE_SNAPSHOT.md)를 사용하세요.

### Desktop restore and previous collection state

Before stopping collection for a reviewed restore, the operator can record only the current healthy ordinary collectors with **복원 전 정상 수집 장비 기록**. Stopped, stale, authentication-held, isolated, or exceptional collectors are not eligible. This does not send device commands or start/stop collection. The capture is limited to the current session and expires; only a verified restore pointer switch can publish a non-secret restart guide. After restart, the same local storage owner, location revision, device/account revisions, role, trusted pin and collection policy must still match. The operator confirms the one-use list of exact device IDs, then uses existing fresh authentication and individual device starts; no password, session or prior permission is persisted or replayed, and no device starts automatically. If the evidence changes, the guide is not available. This is a manual exact-cohort resume guide, not unattended post-restore collection.
