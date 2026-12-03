# AWQM 트레이 상태 표시 인계

작업 브랜치는 `feature/awqm-tray-status`이고 기준 main 커밋은 `a86f4b81f23269e35cc1e5a076b9a0abfa0fb38b`(릴리스 `v1.0.13`)이다. 제품 버전은 `1.0.14`(프리릴리즈 태그 `v1.0.14-rc.1`)로 올렸다. 이번 승인 범위는 별도 작업 브랜치 개발, 필수 자동 검증, 검증용 GitHub 프리릴리즈 게시 및 사용자가 지정한 수신자 1회 안내다. `main` 병합과 정식 릴리스 전환은 별도 승인 대상이다.

### 처음 열었을 때

```powershell
git status --short --branch
git rev-parse HEAD
git diff --name-status a86f4b81f23269e35cc1e5a076b9a0abfa0fb38b...HEAD
gh run list --workflow windows-build.yml --branch feature/awqm-tray-status --commit (git rev-parse HEAD) --event workflow_dispatch
```

실제 후보 SHA는 위의 HEAD다. 원격 후보의 `candidate.json.source_sha`, `tray-validation-result.json`, 해당 run의 `headSha` 및 6개 작업 통과를 함께 대조한다. HEAD가 바뀌면 이전 PASS의 범위도 그 커밋까지다. [현재 CI 절차](../CI_WORKFLOW.md)

### 변경 요약과 검증 진입점

| 단계 | 변경 파일과 확인 범위 |
|---|---|
| Task 1 | [device_monitor.py](../../awqm/device_monitor.py), [device_web.py](../../awqm/device_web.py). 락 안전·비차단 `tray_metadata`/`tray_state`/`tray_snapshot`(SQLite/SSH/비밀번호 미접근, 등록 수 메모리 캐시, 지속·대기 배치·중지·일회 시험 분류). |
| Task 2 | [tray_status.py](../../awqm/tray_status.py), [test_tray_status.py](../../tests/test_tray_status.py). 순수 상태 판정(6개 기본 명령 전체 `parsed`+신선도 검증, CPU만 성공/부분 실패/CPU 보호/시계 역행/예약시각 유예/원격·SCM 단독 미확인, 63 UTF-16 툴팁, `checked_at` vs `all_healthy_at`). |
| Task 3 | [tray_icon.py](../../awqm/tray_icon.py), `awqm/assets/tray/*.ico`(5종, 16/20/24/32/48px), [test_tray_icon.py](../../tests/test_tray_icon.py). 동일 HWND/uID의 `NIM_ADD`/`NIM_MODIFY`/`NIM_DELETE`, 소유 HICON 캐시·해제, 자산 오류 시 stock fallback. |
| Task 4 | [desktop_app.py](../../awqm/desktop_app.py), [test_desktop_startup.py](../../tests/test_desktop_startup.py). 1초 타이머 동기화, 5초 상태 미확인 강등, 비겹침 5초 SCM 캐시, 1→2→5→10→30초 백오프 복구(열린 창 유지·포커스 미탈취), `TaskbarCreated` 복구, 우클릭 요약·트레이 안내, 비차단 idempotent 종료. |
| Task 5 | [windows_runtime.py](../../tools/windows_runtime.py), [windows-build.yml](../../.github/workflows/windows-build.yml), [windows-portable.yml](../../.github/workflows/windows-portable.yml), [test_windows_runtime.py](../../tests/test_windows_runtime.py). `TRAY_ASSETS` 정확 허용 목록과 후보 PyInstaller 데이터 포함(과거 0.42.0 `baseline-source` 빌드 미변경). |
| Task 6 | [tray_validation.py](../../tools/tray_validation.py), [installed_app_validation.py](../../tools/installed_app_validation.py). 호스티드 Windows Server에서 실제 `Shell_NotifyIcon` add/modify/delete·`WM_CLOSE` 숨김·합성 `TaskbarCreated` 복구 및 설치본 숨김/복원/종료 검증. |
| Task 7–8 | [README.md](../../README.md), [CI_WORKFLOW.md](../CI_WORKFLOW.md), [qualified-release.yml](../../.github/workflows/qualified-release.yml), [test_qualified_release_policy.py](../../tests/test_qualified_release_policy.py). `feature/awqm-tray-status` 수동 dispatch 프리릴리즈와 `vX.Y.Z-rc.N` 검증. |

### 남은 미검증 항목 (자동 CI와 구별)

- `WINDOWS_TRAY_UNVERIFIED`: 실제 Windows 11 사용자 세션에서 100/125/150/200% 배율·밝은/어두운 테마 시각 확인, 실제 Explorer 프로세스 재시작, 강제 종료 후 잔상 확인.
- `FIELD_UNVERIFIED`: 사내 실장비 WLC/AAA 연동, 현장 PC 설치 및 72시간 연속 운영 인수.
- UI 스레드 자체가 완전히 정지한 경우 별도 프로세스 watchdog은 이번 범위에 포함하지 않았다.
