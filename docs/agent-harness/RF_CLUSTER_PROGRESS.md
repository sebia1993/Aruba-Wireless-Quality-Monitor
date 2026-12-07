# AWQM 클러스터 RF 분석 인계

대상 브랜치: `feature/awqm-cluster-rf-analysis`. UI 3.0의 착수 기준 `8b3f5f04db911cc9c1df82dabdf4afa3dc259ba1`, main `122e139b95295c9047fef61fd1e43f730c389598`. 착수 시 UI 후보 원장은 Phase 5–6 재검증 중이었다. 이 작업은 이전 지속 개선 자동화와 무관하다.

|단계|상태|증거와 제한|
|---|---|---|
|0 기준선|확인|원격 main/UI와 열린 PR을 조회하고 AGENTS, HANDOFF, FEATURE_MAP, UI_3_PROGRESS를 대조.|
|1 그룹 식별|코어 구현|실제 CLI 파서에 연결된 합성 4+2, 독립 2대, 충돌·주소 별칭·장비 세대·SQLite 재시작. 운영자 표시 그룹, 프로필 세대 및 소속 변경 확인 절차는 미연결.|
|2 지표·저장|부분 구현|물리 Radio 검증·그룹별 관측 정규화, 최신/평균/피크/P95, 단말 anchor 중복 제거, 관측 공백. 운영 표본 저장·보존·집계 버전·업그레이드·버킷 교차 검증 미구현.|
|3 조회·화면|미착수|현재 설치나 UI에는 RF 기능이 노출되지 않음.|
|4 보고서|미착수|XLSX/HTML 미구현.|
|5 최종 검증|미실행|지정된 Windows 후보, 브라우저, 성능, 실장비 및 72시간 미검증.|

## 재현

```sh
python -m unittest discover -s tests -p test_rf_cluster_analysis.py -v
python -m unittest discover -s tests -p test_aos8.py -q
python -m unittest discover -s tests -p test_scheduler.py -q
git diff --check
```

격리 Linux 환경에서 RF 15건, AOS8 14건, 스케줄러 10건, 기존 고정 카드 5건, 기존 클러스터 부하 7건, 총 51건 통과했다. 저장소가 지정한 런타임 의존성을 사용했다. 모의 주소만 사용했고 실장비, 사내 데이터, 기존 사이트·배포는 변경하지 않았다.

## 다음 작업

1. 다른 작업자와 교대할 때 원격 SHA, 최신 UI 3.0 및 이 문서 최신 커밋을 먼저 확인한다. 기존 검증·대기 항목을 정확한 SHA와 대조한 뒤 시작한다.
2. RF 관측의 수명 주기를 로컬과 서비스의 각 Store에 연결한다. 등록 슬롯 재사용과 물리 장비 교체를 구분하는 영속 세대, 관측 가능한 구간과 충돌 보류, 명시적 소속 이동을 우선 검증한다. 아직 모르는 그룹을 과거 표본에 소급하지 않는다.
3. 지표별 샘플의 시점·출처·세대와 raw/5분/1시간 버전·정확한 P95·혼잡 연결 경계를 저장한다. 좁은 범위 필터에서도 혼잡 구간이 측정되지 않은 경계를 건너뛰지 않는지 검증한다.
4. 기존 권한과 마스킹에 연결한 공통 조회로 NOC, Radio 목록·상세·내보내기를 붙인다. 최종 통과 증거는 후보 SHA, 합성/Windows/실장비를 분리해 기록한다. main 병합·태그·게시·메일은 새 승인 대상이다.

## 두 번째 체크포인트 · raw SQLite
새 모듈 `awqm/rf_history.py`는 외부에서 검증된 시점별 소속을 넘겨받아 삽입하고, 재처리를 중복으로 세지 않으며 상충한 관측을 순위에서 제외한다. 새 테스트 2개에서 저장 범위와 0값, 중복·상충 및 배치 롤백을 확인했다. 운영 Store 연결, 스키마 이행, raw 만료·5분/1시간 집계, 브라우저와 보고서는 아직 연결하지 않았다. 외부 입력에서 지표·등급·집계 누락을 확인하기 전에는 UI에서 이 원장에 실제 관측을 표시하지 않는다.

## 14:00 후속 · Store, 정확 집계, 내보내기 검증

- 동일 RF 브랜치 `ba1e2f8`에서 이어갔다. 시작 시 원격 UI `8b3f5f0` / main `122e139` 상태와 진행 원장을 대조했다. 기존 UI 후보의 과거 브라우저 실패 기록은 RF 검증으로 승계하지 않았다.
- `RFStore`는 기존 모드별 AWQM `Store/core.db`에 RF v1 스키마를 가산 이행한다. 기존 데이터에 과거 그룹을 소급하지 않고 모의 그룹에서 재실행·저장 격리·백업 복원까지 검증했다. 장비 그룹에 공급할 실제 등록 증거를 현행 로컬/서비스 러너에서 만들고 연결하는 작업은 남았다. `Generations`는 신원이 유지될 때 동일 세대, 교체나 슬롯 재등록 때 새 세대를 보존한다.
- `Rollups`: 완전히 닫힌 5분/1시간 버킷에 정밀도를 보존한 분포와 손실 없는 샘플을 저장한다. 범위에 완전히 들어가는 버킷만 사용하고 잘린 구간은 원시 자료로 대조한다. P95 10/90 대조, 늦은 반영 및 채널 전환 검증 통과. 원시 삭제, 30일 용량·성능, 운영 배치 스케줄은 아직 검증하지 않았다.
- `rf_reports.py`: 동일 순위 데이터를 사용한 독립 XLSX/HTML 생성기를 추가했다. 저장소 밖 도구인 openpyxl 3.1.5로 생성한 XLSX를 다시 열어 숫자·날짜·문자·0을 확인했다. 실제 화면의 필드 권한·마스킹에 연결한 대조는 미실행이다.
- Linux 관련 시험: RF 29 + AOS8 14 + 스케줄러 10 + 고정 카드 5 + 클러스터 부하 7 + 유지보수 4 + 저장 수명주기 14 = 83건. 명령: `python -m unittest discover -s tests -p '<해당 test_*.py>' -q`. 전체/Windows/현장 시험, 화면, 배포·main 병합 없음.
- 다음: 실제 등록 세대 수명주기 → 기존 수집 회차 입력(SSH 추가 0) → 보존·집계 배치 및 30일 규모 검증 → 모드별 조회 권한/마스킹 → Radio/NOC·상세와 보고서 연동 → 후보 정확 SHA 검증. 승인된 운영 호스트·실장비는 연결하지 않는다.

## 16:20 통합 · `origin/main` (UI 3.0) 병합 및 기준선 검증

- 기준 대조: `origin/feature/awqm-cluster-rf-analysis` `921b46ca5b8c779ebb1940c3b8d272c6a6f422bf`, `origin/main` `5230f3bb227a5872f82b4aa89085528ca2136a1e` (UI 3.0 PR #6 병합), 공통 조상 `8b3f5f04db911cc9c1df82dabdf4afa3dc259ba1` (`4 3` 커밋 차이).
- `feature/awqm-cluster-rf-analysis`에 `origin/main`을 `--no-ff` 병합(`99669b30367eb57e683195e49e4d86e3a1cea5ad`, 충돌 0건). RF 3개 커밋과 UI 3.0 셸·요청/이력 진단 방어를 모두 보존했다.
- 통합 직후 대표 시험(macOS Python 3.13.18 venv, 실경로 TMPDIR): `test_rf_*.py` 29/29 통과, `test_ui3_*.py` 24/24 통과(Node 미설치로 6건 제외), `git diff --check` 통과.
- 다음: Step 2 실제 수집 경로(데스크톱·서비스) 및 등록 세대 연결 → Step 3 집계·보존·공통 조회 API 및 30일 4,000 Radio 규모 검증 → Step 4 UI 3.0 및 XLSX/HTML 연동 → Step 5 전체 회귀·브라우저·Windows Full CI 검증.

## 19:36 후보 구현 완료 · 수집·집계·공통 API·UI 3.0·규모/브라우저 로컬 검증

|단계|상태|증거와 제한|
|---|---|---|
|1 기준 통합|완료|`origin/main` `5230f3bb` (UI 3.0 PR #6) `--no-ff` 병합(`99669b30`), 버전 `1.0.30` → `1.0.31` 상향.|
|2 실제 수집·세대|완료|`RFCollector`를 `build_diagnostic_runtime` + `Engine.pulse`에 연결(데스크톱·서비스 공통, 추가 SSH 0건, 변경 게이팅). `sync_registrations`/`forget_slot`으로 영속 세대·HMAC proof·하드웨어 키 교체·슬롯 재사용·`cluster-aliases.json` 검증 연결.|
|3 집계·보존·API·규모|완료|`rf_rollup_summary_v1`(5m/1h/1d 무손실 요약) 및 `rf_retired_raw_v1` 보호 삭제 트리거, `Maintenance`/`Retention` 백업 선행 7일 원본 만료, `awqm/rf_service.py` 단일 조회·상세·마스킹·내보내기 계층, `rf_reports.py` 확장 열(`J..O`, `A..I` 호환), HTTP/Export/Audit 라우트 연결. 2,000 AP / 4,000 Radio / 4+2 WLC · 30일 · Top 100 실측(`tools/rf_scale_validation.py`) 통과.|
|4 UI 3.0·보고서|완료|종합 현황·NOC 클러스터 RF 카드 및 NOC `group_id` UUID 고정, 실시간 관측 Radio 탭(`#rf-cluster-panel`) 다중 그룹 첫 진입 선택·필터 순서(그룹→대역→기간→Top/정렬/멤버 WLC/채널)·U01 지연 응답 폐기, Radio 상세·전체 분석 2-트랙 단위 분리 SVG 차트·전환/공백 표, 외래 그룹 URL 404 차단, DOM↔XLSX↔HTML 셀 단위 일치 확인(정적 파일 추가 0건, `innerHTML` 0건).|
|5 로컬 회귀·브라우저|완료|전체 unittest·T04·SSH·규모·신규 RF 브라우저(Desktop HTTP + Service HTTPS)·기존 UI 3.0 브라우저 11종 통과.|
|6 Windows Full CI|진행 예정|푸시 후 `.github/workflows/windows-build.yml` 정확 후보 SHA 6/6 잡 검증 예정.|

### 2,000 AP / 4,000 Radio / 4+2 WLC · 30일 · Top 100 실측 (`tools/rf_scale_validation.py`)
- 정합성: 원본(`max_step=0`) ↔ 집계 요약(`max_step=86400`) Top 100 **완전 일치**, 7일 초과 원본 **160,000행** 만료 후 30일 Top 100 불변, `verified_backup`(449.37 ms) + `restore_new`(264.29 ms) 복원 일치, 추가 SSH **0건**.
- 10회 반복 응답 지연 (중앙값 / P95): `live Top 10` 400.29 / 426.69 ms, `1h Top 100` 355.60 / 385.71 ms, `24h Top 100` 694.37 / 755.67 ms, `7d Top 100` 779.42 / 812.02 ms, `30d Top 10` 1,031.30 / 1,054.03 ms, `30d Top 100` 1,028.34 / 1,058.57 ms, `30d Top 100 (WLC+채널)` 720.42 / 731.21 ms, `Radio Detail 24h` 180.33 / 198.36 ms, `30d Top 100 .xlsx` 1,011.17 ms (17.4 KB), `.html` 1,014.76 ms (57.0 KB), `list_rf_groups` 893.38 / 917.71 ms.
- 최대 Python 추적 메모리: **95.21 MiB**.
- SQLite `EXPLAIN QUERY PLAN`: `rf_raw_v1` (`USING INDEX rf_scope_v1`, `USING INDEX rf_identity_v1`), `rf_rollup_summary_v1` (`USING PRIMARY KEY`).
- 저장 용량 실측: 30일 요약(`rf_rollup_summary_v1`) **26.98 MiB** (365일 추정 **328 MiB**), 1시간 원본(4,000 Radio @ 180s safe) **59.14 MiB** (7일 원본 추정 9.7 GiB safe / 29.1 GiB standard, 7일 후 보호 만료).

### 로컬 회귀 및 브라우저 검증 요약 (합성 환경 · macOS Python 3.13.18 / Chromium 159)
- `git diff --check`: 통과.
- `python -m unittest discover -s tests -p "test_rf_*.py" -v`: **34/34 PASS** (`test_rf_live_integration.py` 5건 포함).
- `python -m unittest discover -s tests -v`: **1,198건** 실행, 실패 **0건**, 스킵 **49건**(Windows 전용/Node 미설치), 로컬 macOS 호스트 여유 디스크 3.3%(`<= 5% critical` 가드)로 발생한 데스크톱 디스크 가드 오류 15건은 정상 디스크 픽스처로 해당 5개 모듈 재검증 **39/39 PASS** 확인(`disk_level()` 5% 임계치 미변경).
- `python tests/t04_evidence.py`: **PASS** (`B` 28/28, `M` 11/11, 오탐 0건).
- `python -m tools.ssh_validation`: **PASS** (5/5).
- `python -m tools.ui3_rf_cluster_validation`: **PASS** (Desktop HTTP + Service HTTPS, 4+2 분리, NOC 고정 유지, U01 지연 응답·타 그룹 URL 404 차단, 2-트랙 SVG 차트, 실제 `.xlsx`/`.html` 다운로드 DOM 셀 단위 일치, 1366×768 & 911×512 다크/라이트 가로 넘침 0, 추가 SSH 0).
- 기존 UI 3.0 브라우저 11종 (`ui3_navigation`, `ui3_columns_validation`, `ui3_topology_validation` 96레이아웃, `ui3_settings_validation`, `ui3_session_validation`, `ui3_incident_diagnostics`, `ui3_read_actions`, `ui2_browser_validation` 12조합, `browser_device_validation`, `aos810_replay_validation`, `ui3_performance --cycles 30 --soak-seconds 0` `observations 18/28`, `noc 32/75`, `live_dom/nodes/listeners growth 0`, `extra_ssh 0`): **11/11 PASS**.
- 미완료/현장 구분: `FIELD_UNVERIFIED` (실장비 WLC·사내 4+2 클러스터·72시간 운영 인수), `WINDOWS_TRAY_UNVERIFIED` (실제 Windows 11 100%/150% DPI 트레이·설치·업그레이드 수동 확인). Windows Full CI는 푸시 직후 실행.

## 20:28 인계 후 · main 통합 및 지연 재현 준비

- 착수 당시 원격 RF `21ed35ca8834e0cc217206fc5d5757a9aaa57cb2` (앞 6 / 뒤 8), main `cb891430119c7c1feb0977df35a25e477c158030`. 이 main을 RF 브랜치에 충돌 없이 병합했다. 기존 클라우드 체크아웃 두 곳의 staged 변경은 그대로 보존했으며, 연결 목록에서 오프라인인 사용자 컴퓨터의 Antigravity 작업 폴더는 확인하지 못했다.
- [Windows Full #325](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47805813417): 5/6 통과. NOC 장시간 단계에서 브라우저가 `/api/history` 1건을 10.688초 동안 미완료로 관측했다. 서버 표본에는 해당 시점의 실행 중인 history 단계가 없었고, 마지막 완료 dispatch는 0.031초였다. 브라우저와 서버에 공통 요청 식별자가 없던 로그만으로 SQLite·대기열·응답 송신 중 어느 단계가 원인인지는 확정할 수 없다.
- 진단은 합성 하니스에서만 켜며, 실행별 일회성 익명 라벨로 브라우저의 연결·헤더·완료 상태와 서버의 dispatch·audit·lookup·response write를 대조한다. 장비 주소·원문·토큰·쿼리 값은 기록하지 않는다. 10초 상한, cutoff drain, 120회·화면당 130초 및 Chromium 10세션 시나리오를 그대로 유지한다.
- WLC 메모리, AP 상세 트래픽·외부 AP 후보 및 RF 브라우저 검증 단계를 함께 유지했다. RF 순위는 공통 서비스 Radio 판정을 사용하며 합성 회귀에서 AP-505·AM 원본 관측을 건드리지 않고 서비스 표본에서 제외하는지 검증했다.
- 새 후보 버전 `1.0.32` (`v1.0.32-rc.1` 예정). 설치·현장 검증과 프리릴리스 승인, 이후 main 병합은 별도이며 현재 단계에서 태그·게시·main 병합을 하지 않는다.

## Windows #326 · NOC 지연 재현 및 교정

- [#326](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47811408199), 검사한 통합 커밋 `9da9f54b146132a4e947e20dda08ffe5a90e8831`: RF 4+2·NOC 고정·상세·XLSX/HTML, AP 단말/외부 후보, WLC 메모리·끄기 브라우저 단계 통과. 장시간 NOC 갱신은 실패했고 10세션은 미실행.
- 동일 요청 라벨 2건에서 서버 이력 조회가 실패해 503을 발신했다. Dispatch 0.032/0.125초와 write 완료에 비해, 브라우저는 헤더를 각각 37.839/121.992 ms에 받았는데 본문 완료 없이 11.016/10.391초가 경과했다. 이 실패의 10초 대기는 SQLite에서 보낸 것이 아니라 HTTP 응답 헤더 수신 이후였다. 두 503의 내부 예외 유형은 당시 기록에 없어 SQLite 엔진 잠금으로 단정하지 않는다.
- 공통 API 클라이언트에서 작은 오류 본문을 끝까지 소비한 뒤 기존 오류를 표시한다. 서비스·데스크톱의 상태 처리, 401 만료 처리와 정상 JSON 처리는 그대로다. 이력 요청이 수집기의 짧은 저장 잠금과 겹칠 때 즉시 실패하던 경로는 잠금 인계를 최대 0.35초 기다린다. 장기 쓰기와 미완료 저장은 여전히 실패로 처리한다. 합성 trace는 오류 분류만 더 남기며 원문·주소·토큰은 남기지 않는다.
- 수정 전 두 합성 회귀에서 본문 미소비 및 약 50 ms의 실제 저장 잠금에도 즉시 실패하는 현상을 각각 재현했다. 수정 후 같은 회귀와 긴 잠금 실패 조건을 확인했다. Windows 기존 상한 10초 및 drain·동시 세션 조건은 변경하지 않았다.

## Windows #327 · 요청 수명 통과, 남은 오류 및 NOC 중복 조회

- [#327](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47813494998), 수정 커밋 `d1f0c1d8f8f2dd99ae29dad9dac7a783f25fd10d`: NOC/실시간 장시간 갱신과 10초 요청 수명 검사까지 실행했지만 마지막 브라우저 오류 0건 검사에서 실패했다. 이전의 장시간 미완료 오류는 재현되지 않았고, 10세션 후속 단계는 건너뛰었으므로 전체 통과가 아니다. 구 로그에는 브라우저 오류 종류가 없으므로 추측으로 결론내리지 않는다.
- 이전 추적에서 동일 이력 쿼리가 반복 발행되는 것을 확인했다. NOC 이력 캐시는 일반 게시 시각이 아니라 해당 Radio의 실제 새 관측 시각·시간 범위·WLC 범위를 사용한다. 같은 기간의 화면 재그리기는 한 요청을 공유하며 새 관측·기간·범위는 다시 읽고, 실패 시 다음 갱신에 다시 읽는다. WLC 범위 필터는 요청과 서버 저장소 조회를 같이 검증했다.
- 브라우저 오류 0건 기준은 유지하고, 실패 로그에는 합성 API 경로와 HTTP 코드, 오류 종류 건수만 남긴다. 120회·130초, 10초 상한, cutoff drain, 10세션 기준은 유지한다.

## Windows #328 · 서비스 Radio 화면의 RF 로딩 유지

- [#328](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47815560880), 검사 SHA `9db6de35da1a441f5d5ae696c438eb1f51c9c83e`: Windows, 설치, 일반 사용자, 서비스, 의존성 5개 통과. Chromium 서비스 HTTPS의 종합현황 → RF 그룹 진입 시 5초 안에 로딩 종료를 확인하지 못해 브라우저 작업이 실패했다. NOC 장시간·10세션은 이 실행에서 모두 미실행.
- 일반 Radio 목록 갱신이 먼저 끝나면 포커스가 없는 RF 패널을 새로 그려, 진행 중인 RF 응답의 연결/세대 검사를 무효화할 수 있었다. 패널이 로딩 중이면 같은 DOM을 유지한다. 그룹 변경의 구 응답 폐기와 현행 동작은 보존한다. 로컬 Node에서 기존/수정 전환 조건을 검증했고, 서비스 HTTPS 브라우저 시험에는 그룹 조회를 지연시킨 상태에서 Radio를 새로고침해 동일 패널을 유지한 채 원래 조회가 끝나는지 확인하는 회귀를 추가했다. 이전 5초 검증 상한을 늘리지 않았다.

## Windows #329 · 읽기 전용 이력 조회와 수집 중 저장 사이의 경합

- [#329](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47818729577), 검사 SHA `a7fc41f7d9b25c754ff1ecba4bef9643f884cc79`: 기존 서비스 RF 로딩 회귀, 4+2·내보내기, WLC 메모리·AP 분석 통과. 전체 5/6. NOC 장시간 갱신은 미완료 요청 10초 초과가 아니라 브라우저의 `/api/history` 503 두 건(0.391초 및 0.031초) 때문에 실패. 후속 Chromium 10세션은 미실행.
- 한 요청의 서버 라벨은 `lookup_and_store → storage_pending`과 일치했다. 다른 요청은 서버 최근 기록 창에 남지 않아 동일 원인이라고 단정하지 않는다. 데스크톱 읽기 전용 저장소와 수집 쓰기 저장소의 잠금이 별개이므로, 원자적 쓰기 전 단계의 영속화 영수증을 읽는 동안 짧게 관측할 수 있다. 이력 읽기는 그 영수증이 비워질 때까지 최대 2초 범위에서 짧게 재확인하며, 그 사이 읽기 잠금을 반환한다. 영수증이 남아 있으면 여전히 실패하고 조회가 강제로 복구하거나 불완전한 행을 쓰지 않는다.
- 실제 합성 쓰기 저장소의 저장 복구를 지연시킨 뒤 별도 데스크톱 읽기 전용 저장소에서, 수정 전에는 일시적인 저장에서도 실패하고 수정 후에는 완전히 저장된 10번째 관측을 반환함을 검증했다. 제한 시간이 지나면 history 함수 자체를 호출하지 않는 것도 검증했다. 기존 10초 요청 수명, 무오류, 120회/130초 및 10세션 성능 기준은 변경하지 않았다. 현재 공개 프리릴리스는 생략하고 검증 완료 뒤 사전 승인된 main 병합·정식 릴리스를 우선한다.

## Windows #330 · RF 브랜치 전체 자동 검증 통과

- 검증한 제품 SHA `8073b8e168c0cb931c3c4b67c1739327234d68ad`: [Windows Full #330](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47821587379) 첫 시도에서 Windows, 브라우저, 서비스, 설치, 의존성, 일반 사용자 실행 **6/6 통과**. 4+2/NOC 고정/상세 차트/XLSX·HTML 값 일치, 120회·130초 실시간/NOC 갱신 및 Chromium 10개 세션이 모두 실제 실행되어 통과했다.
- 같은 실행의 [설치 파일 아티팩트](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47821587379/artifacts/16062115850)와 [브라우저 증거](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47821587379/artifacts/16060943991)를 보존했다. 로컬 합성 회귀 1,236건 실행, 실패 0건, 환경별 스킵 39건.
- 사용자의 사전 승인에 따라 main 병합 및 정식 릴리스를 우선한다. 정식 배포는 병합 후 정확한 main SHA에서 전체 검증을 다시 통과해야 한다. 실제 WLC 4+2에서 72시간 및 실제 Windows 11 100%·150%에서 트레이/설치/업그레이드는 미검증이다.
