# AWQM 일반 점검 원문 상시 열람 인계 (v1.0.15)

> **v1.0.15 당시 기록** · 아래 정밀 실행·추가 명령 경로는 이 버전의 구현·검증 이력이다. 2026-12-03 원문 보기 개편 후 로컬 웹에서는 일반 점검의 최근 스냅샷을 연다. 현재 절차와 SHA별 검증 상태는 [현장 진단](../DIAGNOSTIC.md)과 [현재 작업 인계](HANDOFF.md)를 따른다.

## 기준 및 후보 정보

- **작업 브랜치:** `feature/routine-raw-viewer`
- **기준 `main` SHA:** `a86f4b81f23269e35cc1e5a076b9a0abfa0fb38b` (당시 제품 버전 `1.0.13`)
- **제품 버전 / 대상 프리릴리스 태그:** `1.0.15` / `v1.0.15`
  - 원격 릴리스 목록 확인 시 기존 `v1.0.14` Draft 프리릴리스(`feature/cli-raw-console-style`)가 이미 존재하므로, 기존 태그·릴리스를 덮어쓰지 않고 더 높은 미사용 숫자 제품 버전 `1.0.15`를 채택했다.
- **후보 SHA 확인:**

```powershell
git status --short --branch
git rev-parse HEAD
git diff --name-status a86f4b81f23269e35cc1e5a076b9a0abfa0fb38b...HEAD
gh run list --workflow windows-build.yml --branch feature/routine-raw-viewer --commit (git rev-parse HEAD) --event workflow_dispatch
```

## 핵심 구현 요약

1. **수집 캡처와 화면 열람 권한 분리 ([`awqm/local_capture.py`](../../awqm/local_capture.py))**
   - 일반 점검·일반 1회 실행의 기본 6개 명령을 수동 observer(`RecentCaptureRun`, `passive=True`)로 staging 후 완료된 불변 `_RecentSnapshot`으로 원자 공개한다.
   - 유한 로컬 메모리 한도: 명령당 원문 128 KiB / 정규화 131,072자 / 표 65,536자, 전체 논리 예산 32 MiB(`RECENT_MAX_BYTES`), 최대 128개 snapshot(`RECENT_MAX_SNAPSHOTS`), 동시 staging 8개(`RECENT_MAX_STAGING`), 동시 열람 grant 4개(`MAX_GRANTS`, 300초).
   - 결정적 eviction(`(last_accessed, snapshot_id)`), 동일 명령 미고정 우선 회수, 폐기 콜백의 lock 외부 실행, 일반 stop(보관 유지)과 삭제·계정 변경·관리 IP 변경·SSH 키 불일치·운영 전환·앱 종료(epoch 증가 및 즉시 폐기) 분리를 구현했다.
2. **수집 경로 수동 연결 및 오류 격리 ([`awqm/ssh_shell.py`](../../awqm/ssh_shell.py), [`awqm/diagnostic.py`](../../awqm/diagnostic.py), [`awqm/device_monitor.py`](../../awqm/device_monitor.py))**
   - `_CommandCapture` 및 `collect_readings()`는 `passive=True` 캡처의 예외를 격리해 본 수집·파싱 결과를 변경하지 않으며, passive 캡처로 정밀 추가 명령(`client`/`neighbors`) 실행을 금지한다.
   - `DeviceMonitor`는 요청 token과 `identity_epoch`를 추적해 `stop()` 시 진행 중 staging만 취소하고 확정 snapshot은 유지하며, `forget()`·`key_changed`·계정/정체성 변경·`close()` 시 즉시 무효화한다.
3. **로컬 전용 열람 API 계약 ([`awqm/device_web.py`](../../awqm/device_web.py))**
   - 일반 snapshot의 각 `source`에 검증된 최소 `capture` sidecar(`snapshot_id`, `run_id`, `captured_at`, `availability`, `relation`, `mode`, `truncated`)만 포함하며 원문 본문은 절대 포함하지 않는다.
   - `POST /api/desktop/local-capture`에 `open` 액션과 snapshot-grant 기반 `view`/`check`/`close`를 추가하고 기존 정밀 진단 1회 실행 계약을 유지한다.
   - `open/view/check/close` 경로는 추가 SSH 연결이나 재로그인을 발생시키지 않으며, 공유 HTTPS 웹(`/local-capture.js`, `/api/desktop/local-capture`)은 404 차단을 유지한다.
4. **일반 점검 원문 열람 UI 및 ① 전용 콘솔 스타일 ([`awqm/static/local-capture.js`](../../awqm/static/local-capture.js), [`awqm/static/devices.js`](../../awqm/static/devices.js), [`awqm/static/devices.html`](../../awqm/static/devices.html), [`awqm/static/devices.css`](../../awqm/static/devices.css))**
   - 정밀 진단 체크 없이 `명령 결과 → 수집 원문 보기`에서 열기·닫기·재열람·탭 새로고침 후 재열람·점검 중지 후 재열람이 가능하다.
   - 열린 원문 창은 선택한 snapshot과 고정 진단(`#capture-snapshot-diagnostics`)을 유지하고, 현재 페이지 표시는 별도 문맥(`#capture-page-context`)으로 분리하며, 새 결과 도착 시 `최근 원문 열기` 버튼으로 명시 전환한다.
   - 전용 다크 모노스페이스 콘솔 스타일(`.cli-raw-output`)은 **① SSH 수신 원문**(`#capture-data pre.cli-raw-output`)에만 적용했으며 ② 정규화 텍스트, ③ 파싱 표, 주변 대시보드는 기존 스타일을 유지한다.
5. **문서·스킬·릴리스 게이트 정비**
   - [진단 절차](../DIAGNOSTIC.md), [기능 맵](FEATURE_MAP.md), [결정 기록](DECISIONS.md), [CI 절차](../CI_WORKFLOW.md), [검증 스킬](../../.agents/skills/awqm-verify/SKILL.md) 및 [로컬 진단 참조](../../.agents/skills/awqm-verify/references/features/local-diagnostics.md)를 새 정책에 맞췄다.
   - [`.github/workflows/qualified-release.yml`](../../.github/workflows/qualified-release.yml)은 `feature/routine-raw-viewer`의 명시적 `workflow_dispatch` 프리릴리스 게시만 허용(일반 Push 자동 게시 없음)하며, `head_branch`·40자리 SHA·6개 CI 작업·단일 `AWQM.exe` 해시·사후 `prerelease == true` 검증을 유지·강화했다.
   - [`.github/workflows/windows-build.yml`](../../.github/workflows/windows-build.yml), [`tools/installed_app_validation.py`](../../tools/installed_app_validation.py), [`tools/hosted_standard_user_validation.ps1`](../../tools/hosted_standard_user_validation.ps1)은 공개 `v1.0.13` (`AWQM.exe`, SHA-256 `dce1923b7f00c8a283af4868bc4cd3ed690ce3408f0110ae6fb80ca243279a6c`)에서 `1.0.15`로의 표준 사용자 업데이트 검증을 수행한다.

## 합성 ON/OFF 비교 벤치마크 (개발 환경 합성 수치 — 실장비 성능 아님)

- **실행 환경:** Python 3.12.16, Linux 6.18.65 x86_64 (2 vCPU), 인메모리 합성 SSH 채널(`InteractiveChannel`)
- **합성 입력:** WLC 4대 × 5회전(총 20회 실행, 매 회 기본 6개 명령 전부 수행), Radio 600행(79,509 B) + AP Database 2,000행(216,260 B, 128 KiB 캡처 한도 초과 상태에서도 파서는 2,000행 전체 정상 파싱)
- **동등성:** CLI 송신 명령 시퀀스 100% 일치(`cli_calls_identical=true`), 파싱 결과·행 수 100% 일치(`parsed_results_identical=true`)
- **측정 결과:**
  - 캡처 OFF: 총 `8,960.25 ms` (`448.01 ms/run`), RSS `22.07 → 31.83 MiB` (`+9.76 MiB`), 보관 `0 B` / `0 snapshots`
  - 캡처 ON: 총 `13,587.69 ms` (`679.38 ms/run`), RSS `30.71 → 38.02 MiB` (`+7.31 MiB`), 보관 `2,015,856 B` (~`1.92 MiB`) / `24 snapshots` (4 WLC × 6명령, 이전 회전 자동 회수), `pinned=0`, `grants=0`, `staging=0`

## 로컬 검증 결과 (최종 커밋 직전 리눅스 개발 환경)

- 신규·갱신 단위 시험 및 전체 단위 시험 스위트: 최종 커밋 전 전체 실행 결과로 확인(아래 CI 실행과 동일 SHA 기준)
- 합성 브라우저·재생·SSH 검증:
  - `python3 -m tools.browser_device_validation --output <scratch>/device.json`: **PASS** (`routine_raw_viewer_lifecycle=true`, `raw_console_style_pane1_only=true` 포함 전 항목 통과)
  - `python3 -m tools.aos810_replay_validation`: **PASS** (`first_mismatch=null`, `diagnostic_table_preview=matched`, `radio_total_mismatch=matched`)
  - `python3 -m tools.ssh_validation`: **PASS** (`pinned_rsa_sha2_shell`, `auth_only_no_shell`, `changed_key_rejected_before_auth`, `bad_password_rejected`, `missing_pin_rejected_before_connect`)

## Windows full CI · 프리릴리스 · 미검증 범위

- 최종 후보 커밋 Push 후 `windows-build.yml` (`workflow_dispatch` on `feature/routine-raw-viewer`)에서 6개 작업(`windows`, `browser-ui`, `dependency-audit`, `service-lifecycle`, `installed-app`, `standard-user-launch`, `v1.0.13 → 1.0.15` 업그레이드 포함)을 동일 run attempt로 검증한다.
- 검증 통과 후 `qualified-release.yml` (`workflow_dispatch`)로 `v1.0.15` 공개 프리릴리스(`draft=false`, `prerelease=true`, `make_latest=false`)를 게시하고 공개 다운로드 `AWQM.exe`의 SHA-256을 독립 대조한다.
- **`FIELD_UNVERIFIED` (사용자 담당):** 실제 사내 WLC/AAA 연결, 대상 Windows 11 PC 현장 설치·재부팅 및 72시간 연속 운영 인수. `main` 병합과 정식 Latest 릴리스 전환은 본 작업 범위 밖이다.
