# AWQM 1.0.16 통합 릴리즈 인계

2026-12-03 소유자가 다음 세 브랜치의 `main` 병합, 정식 릴리즈 게시, 지정 수신자에게 버전별 직접 다운로드 링크 1회 발송을 승인했다. 개인 수신 주소는 저장소에 기록하지 않는다.

| 통합 대상 | 기준 커밋 | 주요 기능 |
|---|---|---|
| `feature/awqm-tray-status` | `b66b264b0c24d420bdc538350455e9d748450da8` | Windows 트레이 실행·수집 상태와 복구·종료 |
| `feature/routine-raw-viewer` | `9a0a704163918806b0936230a5694076d952be0f` | 정기 수집 원문의 제한된 메모리 보관과 재열람 |
| `feature/cli-raw-console-style` | `710f20e4c4f4a07e0eaf539c2f3289973d66f546` | ① SSH 수신 원문의 콘솔 디자인 |

통합 기준 main은 `a86f4b81f23269e35cc1e5a076b9a0abfa0fb38b`다. 별도 `fix/ap-table-format-recognition` 브랜치는 이번 승인 대상에 포함하지 않는다. 통합 후보 브랜치는 `release/awqm-1.0.16`, 제품 버전은 `1.0.16`이다.

## 통합 시 보존한 계약

- `CaptureStore`를 모니터와 로컬 API가 공유한다. 점검 중지는 마지막 확정 원문을 유지하고, 장비 삭제·계정 변경·만료는 원문과 열람 권한을 폐기한다.
- 트레이는 경량 상태만 읽는다. 원문·비밀번호·SQLite 조회를 트레이 갱신에 추가하지 않는다.
- 원문 화면의 snapshot 고정·최신 원문 전환을 유지한다. 콘솔 디자인은 ①에만 적용하며 ② 정규화 텍스트와 ③ 파싱 결과의 의미를 바꾸지 않는다.
- Windows 패키지에 트레이 아이콘 자산을 포함하고, 실제 설치본 트레이 검증과 공개 `v1.0.13` 업그레이드 검증을 모두 수행한다.

## 후보 검증과 게시

`python -m unittest discover -s tests -v`, `python -m tools.browser_device_validation`, `python -m tools.aos810_replay_validation`로 통합 동작을 확인한다. 정확한 후보 SHA의 Windows full CI에서 `windows`, `browser-ui`, `dependency-audit`, `service-lifecycle`, `installed-app`, `standard-user-launch` 6개 작업이 모두 성공해야 한다.

성공한 후보 SHA를 `main`에 fast-forward 반영한다. 그 후 같은 파일 트리를 유지하는 명시적 정식 게시 요청으로만 새 태그와 릴리즈를 만든다. 기존 태그·릴리즈를 덮어쓰지 않는다. 게시 절차는 [CI 안내](../CI_WORKFLOW.md)를 따른다.

배포 자산은 `AWQM.exe` 하나다. 같은 실행의 `AWQM-unified-installer`와 `AWQM-candidate-evidence`를 확인하고, 공개 버전별 직접 다운로드에서 다시 받은 EXE의 SHA-256을 대조한다. 릴리즈 API의 `draft=false`, `prerelease=false`, 최신 정식 릴리즈 및 업로드 완료 상태를 확인한 뒤 지정 수신자에게 1회 안내한다.

## 검증 범위와 재개 시 확인

이 문서는 검증 계획과 승인 범위를 기록한다. 실제 통과 여부는 해당 SHA의 CI run/job 결과, 후보 증거, 공개 릴리즈와 발송 결과로 확인한다. 이전 세 브랜치의 성공 기록으로 통합 후보의 통과를 대신하지 않는다.

- `WINDOWS_TRAY_UNVERIFIED`: 실제 Windows 11 사용자 세션의 100/125/150/200% 배율·밝은/어두운 테마, 실제 Explorer 재시작, 강제 종료 뒤 잔상 확인.
- `FIELD_UNVERIFIED`: 사내 WLC/AAA, 현장 PC 설치, 72시간 연속 운영 인수.
- UI 스레드 전체 정지를 감시하는 별도 프로세스 watchdog은 포함하지 않는다.
