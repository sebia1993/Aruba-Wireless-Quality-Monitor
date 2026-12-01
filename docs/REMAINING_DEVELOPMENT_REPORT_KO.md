# AWQM v1.0.0 잔여 개발 결과

아래 명령은 해당 개발 후보 기준이다. 1.0.0 소스에서는 합성 규모 시험을 `python -m tools.scale_validation`으로 실행한다.

2026-12-02 · `feature/unified-launcher` · 개발 빌드 **0.51.0**

0.50.7 설치본에서 업데이트를 시험할 수 있도록 숫자 버전을 올렸다. v1.0.0 정식 버전은 현장 인수와 출시 승인 후 부여한다. 개발에서는 합성 장비, 로컬 SQLite, 루프백 HTTPS, Windows CI를 사용했다.

## 대조 기준

착수 시 로컬과 원격 기능 브랜치는 모두 `4769d97db61ae602e28cecd9cb8b423ac9f31287`였고, 원격 main은 `6528aa6823c7d5e1c5ad2dafab5ef4576d8e7151`였다. 기능 브랜치가 6커밋 앞섰다. 첨부 지시서 작성 당시 진행 중이었던 0.50.7의 Windows CI는 성공했고 같은 버전의 프리릴리스가 있었다. [기준선 CI](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46676454352)

원본 기획서의 FR-01~12, §3의 수집 계약, §6의 원인 분석, §7~9의 화면·저장·인증, T01~08과 G1~5를 읽고 현재 소스·테스트와 대조했다. 배포 흐름은 이후 승인된 단일 EXE·로컬 장비 설정·보호 서비스 기준을 적용했다. [원본 기획서](https://drive.google.com/file/d/10uncOf1nGIjtJ_baNNvrIhMd221yCsV_/view) · [단일 EXE 지침](https://drive.google.com/file/d/1op7KxfGKNcHUSjHAuJUx68MKwh6kmGti/view) · [12월 1일 검토 기록](https://drive.google.com/file/d/17wmFRV632jGwBd95F1niQC9tPqQctOpM/view)

## RD별 구현과 검증

파일은 저장소 기준 경로다. 커밋의 전체 변경 파일은 `git show --stat <SHA>`로 확인할 수 있다. 테스트 묶음의 개수에는 중복이 있으므로 전체 통과 수에 합산하지 않는다.

| RD · 관련 FR | 상태 | 실제 구현 또는 재사용 | 주요 파일 및 커밋 | 검증과 남은 조건 |
|---|---|---|---|---|
| 01 · 01/03/08/09/11/12 | implemented_verified | 서비스 상태 조회는 수집을 중지하지 않는다. 명시적 전환 후 SSH가 모두 종료되면 승인 주소 유무를 확인하고 실제 HTTPS 로그인으로 이동한다. 기존 단일 수집권·별도 인증·다섯 운영 메뉴를 재사용했다. | `awqm/{desktop_app,device_web}.py`, `awqm/static/devices.{html,js}`, `tests/test_local_handoff.py`, `tools/browser_device_validation.py` · `b1023d4` | 소유권 9건, 전환 4건, HTTP 진입 2건 및 Chromium 전환 시험. 수집권은 한 Windows 호스트에서 공유한다. 별도 PC 사이의 WLC 담당 범위는 현장 배치에서 지정한다. |
| 02 · 03/05/06/08/10 | partial | 운영 승인을 받은 Radio·물리 AP·RF 세대·사건·부하에 근거해 오래 기다린 AP와 공통 사건 대표를 선택한다. 수동/자동 접수·취소·보류·완료를 보호된 core.db에 기록한다. 재시작 때 대기 문맥 소실, 만료, 실행 결과 불명을 구분한다. | `awqm/{selection,live_clients,engine,worker,service_runtime,durable_jobs,jobs,manual_jobs,storage}.py`, `tests/test_protected_job_flow.py` · `8b4cc28`, `143628c`, `f0fc69c` | 회귀 44건. 다중 WLC 상한·취소·중복·강제 종료·디스크 실패·승인 철회·복원 확인. 계정 개인 관심 대상을 서비스 전체 자동 우선순위에 쓰는 정책은 미승인이다. 관심 화면에서 수동 예약은 가능하다. [작업 원장](MANUAL_JOBS.md) |
| 03 · 01~05 | partial | D10/D11/D12/V02에서 명령 에코, 대상, 하위 출력의 상충을 거부한다. D11 비교 파일에도 대상 검사를 적용했다. 기존 D03/D07 및 C08/C09/C11/D06/D09 수집기를 유지했다. | `awqm/{aaa_cluster_essid,aos8,arm_rf_summary,standby_bss,client_info_airtime,probe}.py`, `tests/test_official_cli_parsers.py` · `8375810` | 관련 회귀 85건. C10 행 구조, D10 개별 MAC 응답, D12 상세 이력, V02 standby 전용 레이아웃의 운영 수집은 공개 근거 부족으로 보류했다. [명령·버전·필드 매트릭스](CLI_VALIDATION.md) |
| 04 · 04/05/06/07/09 | partial | 단말군의 SSID·시각·영향 대상이 일치할 때 후보를 선택한다. 신원 누락, 범위 밖 RF 값, 승인 상실, D03 카운터 감소는 미확인으로 처리한다. 기존 평가기·13개 코드·revision과 보고서를 재사용했다. | `awqm/cause_candidates.py`, `tests/{test_cause_candidates,test_labelled_cause_boundaries}.py` · `1825b32`, `5845585` | 원인·Epoch·DB 재조회·보고서 관련 회귀 63건. 별도 RF07/08 혼합·경계 20개 정답 중 20개 일치. D11 실측 단위·범위와 운영 rate 분포/오버헤드가 미확정이므로 실측·추정 수치는 보류했다. [Airtime 및 RF01/02 기준](AIRTIME_VALIDATION.md) |
| 05 · 02/08/11 | partial | 계정별 물리 AP 관심 대상을 키 기반 지문으로 저장하고 Radio 토큰이 바뀌어도 현재 AP를 찾는다. 로컬 AP 그룹 검색, 관리자 전용 현재 AP 관리 IP·그룹과 보존 이력 검색을 추가했다. | `awqm/{user_interests,search_filters,diagnostic_view,diagnostic_web,device_web}.py`, `awqm/static/diagnostic.js`, `tests/{test_user_interests,test_global_search}.py` · `b3252c4`, `ae1b5e1`, `9cc2c57` | 계정 격리·동시 저장·오프라인 삭제·백업 복원·권한·브라우저 재열기 검증. 단말 관심은 탭 수명까지다. 단말 식별자 회전을 넘어서는 개인 추적과 원문 MAC/IP/사용자명의 장기 검색은 미승인이다. |
| 06 · 07/09/10/11 | implemented_verified | 수집된 AP·WLC·대역·SSID·기간으로 허용된 단말 접속 이력을 찾고, 관리자가 DB·디스크·역할 수·보존 정책·작업 상태를 조회한다. 기존 사건 상태·공통 사건·운영자 검토·HTML/CSV·주간보고를 재사용했다. | `awqm/{association_history,auth,maintenance,diagnostic_web}.py`, `awqm/static/diagnostic.js`, `tools/browser_validation.py` · `ae1b5e1` | RD-05/06 기본 회귀 60건, 후속 검색 회귀 29건, 브라우저 시나리오 12개. Radio 원시 7일·5분 30일·시간 365일, 연결 이력 30일, 종료 사건 365일. 실제 정리에는 기존 로컬 승인·백업 조건을 적용한다. [이력](ASSOCIATION_HISTORY.md) · [권한과 관리 화면](DIAGNOSTIC_WEB.md) |
| 07 · 10/11/12 | implemented_verified | 0.51.0 단일 설치 후보, 소스에서 실행하는 합성 시험, 설치 파일 해시·native runtime·고정 의존성·CycloneDX 빌드 환경 SBOM을 연결했다. 기존 트레이·업데이트·SCM·DPAPI 시험을 유지했다. | `VERSION.txt`, `awqm/__init__.py`, `tools/{candidate_evidence,windows_runtime}.py`, `.github/workflows/windows-build.yml`, `docs/VALIDATION.md`, `README.md`, `AGENTS.md` · `d0e3ef2` | 후보 식별자·해시 회귀 및 동결 모듈 검사. G3의 실제 대상 PC 재부팅 및 기업 정책 시험은 사용자 인수다. [후보 재현 절차](VALIDATION.md) |
| 08 · 01~12 | partial | 전체 회귀에 WLC별 시차를 둔 실제 60초 주기 시험과, 10개 인증 브라우저가 조회하는 동안 새 Radio 관측이 SQLite에서 화면까지 전달되는 시험을 추가했다. | `awqm/{scale_validation,cadence_validation}.py`, `tools/{browser_load_validation,browser_ingestion_validation}.py`, 관련 테스트 · `d0e3ef2`, `18bdf14` | T01~08의 개발자 실행과 잔여는 아래에 기록했다. 109,920,000행 시험, 기업 장비, 대상 PC, 실제 72시간은 별도다. |

### Windows 업그레이드와 화면 반영 추가 검증

Windows 전체 회귀 중 자격이 없는 로컬 설정 요청에서 403 응답을 읽기 전에 TCP 연결이 종료되는 문제를 두 번 재현했다. `d206020`에서 `awqm/desktop_web.py`가 403을 먼저 보낸 뒤 작은 요청 본문을 시간·크기 제한 안에서 폐기하도록 수정했다. 장비 동작을 호출하지 않는 회귀 3건과 루프백 요청 500/500건에서 응답을 확인했다. 인증서 만료 경계 회귀는 만료된 연결의 수락 거부를 직접 확인한다. `73d93af`에서는 30.5일·7.5일도 검사해 30일·7일 경고가 실제 만료 시각을 기준으로 동작함을 확인했다.

RD-07의 Windows 11 업그레이드 시험은 `tools/windows11_installer_validation.py --upgrade-from-v0507`으로 실행한다. `3f6a90e`에서 0.50.7 기준 EXE의 공식 해시 일치를 설치 전에 확인하고 성공 시 두 EXE의 해시를 기록하도록 했다. 다른 해시와 기존 설치 프로필을 거부하는 회귀 2건이 통과했다. 대상 PC에서 수행하는 절차는 [Windows 인수 명령](CI_WORKFLOW.md)에 있다.

RD-08은 `fb1a4fb`에서 `awqm/service_runtime.py`의 새 Radio 관측 발행과 상태 파일 기록 주기를 분리하고 `awqm/static/diagnostic.js`에서 연속 알림 후 마지막 화면 갱신을 보장했다. Windows 11에서 `tools/browser_load_validation.py --active-collection`을 실행한 결과, 10개 세션·2회 수집에서 신규 Radio 8,000건, 수집 중 조회 590건의 렌더링 P95 0.448초, 전체 Radio의 마지막 DB 커밋부터 수동 조작 없이 화면에 표시되기까지 20건의 P95 1.248초(기준 2초 이내)였다. 서비스 및 브라우저 관련 회귀 26건과 JS 문법 검사가 통과했다.

## FR별 인수 상태

| FR | 개발자 상태 | 검증한 동작과 잔여 인수 조건 |
|---|---|---|
| 01 · WLC/클러스터 | partial | 4 WLC 독립 Worker와 읽기 전용 클러스터·부하·앵커를 검증했다. C10 및 대상 7240XM 클러스터 역할은 보류·현장 확인 대상이다. |
| 02 · 식별·중복 제거 | partial | AAC·물리 AP·Radio 매핑·중복 보류·연결 이력·계정별 AP 복원을 검증했다. D10 MAC 및 V02 standby 전용 판독은 보류했다. |
| 03 · 적응형 수집 | partial | 기본 수집 우선, WLC당 CLI 1개, 쿨다운·상한, 60초 슬롯, 공통 원인 대표와 재실행 방지를 검증했다. 개인 관심 목록의 자동 선별 활용 정책과 현장 부하는 미확인이다. |
| 04 · 단말 활동·Airtime | partial | 정성 간접 후보 및 별도 합성 실측·추정 계약을 검증했다. AP-535에서 의미가 검증된 운영 수치 입력은 보류했다. |
| 05 · RF/AP/컨트롤러 조사 | partial | 승인된 정밀 경로의 부하·대상·Epoch 검사를 확인했다. 고급 상세 이력·관리 프레임·물리 업링크 의미는 명령별 승인 조건을 따른다. |
| 06 · 원인 후보 | partial | 동시간대 비교군·반대 증거·복합 후보·신뢰도 상한·검토 revision을 SQLite와 출력에서 검증했다. RF01 최대 송신/평균 2배 및 RF02 정렬군 평균 이상 조건은 기존 규칙으로, 원본의 정성 기준에 없는 수치다. 정책 인수 대기다. |
| 07 · 장애 및 정상화 | implemented_verified | 지속·정상화·이력·공통 사건·검토를 합성 자료로 검증했다. 실제 서비스 영향과 운영자 조치는 현장에서 기록한다. |
| 08 · 관심·검색·예약 | partial | AP/Radio 계정 저장, 단말 탭 보관, 조회·검색 역할 분리, 정밀 예약을 검증했다. 사내 개인정보 정책을 넘는 원문 검색·지속 추적은 보류했다. |
| 09 · 과거·보고서 | implemented_verified | 보존된 관측의 시점·연결 범위, 사건 보고서, HTML escape·CSV 수식 보호·주간보고 및 운영자 검토를 확인했다. 과거 자료가 없는 구간은 미측정이다. |
| 10 · 보존·복구 | partial | SQLite 단일 writer, Spool, 강제 종료, 보존·백업·새 경로 복원, 대표 크기 조회를 검증했다. 후보의 전체 크기 retained-full이 남는다. |
| 11 · 계정·권한·감사 | owner_validation_pending | 루프백 HTTPS/WSS, 역할 차단·CSRF·토큰 회전·세션 철회·감사를 검증했다. 사내 CA, 실제 Aruba 개인 계정 및 승인 범위는 사용자 인수다. |
| 12 · Windows | owner_validation_pending | 설치·재실행·표준 사용자·서비스 계정·업데이트·롤백은 후보 CI 결과로 확인한다. 대상 Windows 11 및 실제 재부팅·장기 운전은 사용자 인수다. |

## T01~08 검증 및 출시 게이트

기존 로컬 검색은 장비 캐시의 SSID·BSSID와 WLC 이름·주소를 지원한다. 관리자 이력 검색은 보존된 연결의 SSID를 정확히 비교한다. 연결 이력은 같은 상태의 첫 관측과 마지막 관측을 보관한다. 중간 시각의 단말 접속 지속 여부는 관측하지 않은 구간으로 남긴다.

FR-09의 장애 과거 시점 조회는 선택한 KST 시각까지 기록된 사건 revision과 운영자 검토를 읽는다. 이후 추가된 후보·검토·정상화 정보는 제외한다. 과거 시점 행의 시각은 당시 저장된 가장 최근 사건 revision을 가리킨다. 과거 상태 복원은 보존 중인 사건에 한한다. `2a8750c`에서 `awqm/incidents.py`의 독립 WAL 조회, `awqm/diagnostic_{view,web}.py`의 인증된 조회, 운영 화면을 연결했다. SQLite 이력 회귀 17건이 통과했다. 조회가 2초 연산 예산을 넘으면 운영 수집을 막지 않고 조회 불가로 응답한다.

FR-09의 Radio·사건·관리자 CL02 HTML/CSV는 내부 작업 큐에서 생성하고 요청한 세션만 다운로드할 수 있다. 기존 직접 다운로드도 지원한다. 같은 커밋의 `awqm/{diagnostic_exports,report_jobs,audit}.py`에서 계정 권한, CSRF, 감사, 큐·메모리 상한과 결과 만료를 검증했다. FR-11은 인증서 만료 30일 이내 갱신 안내, 7일 이내 긴급 경고, 만료 후 연결 차단을 구분한다. 보고서 큐 5건, HTTPS 4건, UI 경합 5건, Chromium 데스크톱·모바일 12개 시나리오가 통과했다. Chromium에서 큐 접수 응답(202)과 내려받은 실제 CSV 바이트도 확인했다. [운영 화면 및 보고서](DIAGNOSTIC_WEB.md)

- **T01~03**은 문서형 CLI, SSH 세션/페이징, 앵커·중복/재접속, 승인 및 부하 보호, 예약·복구를 합성 회귀에서 확인한다. 실제 WLC 인증이나 사내 장비 호환 결과는 현장에서 판단한다.
- **T04**는 필수 분석 fixture와 추가 경계 정답을 사용한다. RF07/08 추가 20건의 분모는 해당 정답 집합이다. 원인 분류 전체의 현장 정확도와는 구분한다.
- **T05**는 실제 SQLite를 사용한다. 32 Radio 대표 보존 시험은 879,360행이며 전체 109,920,000행 합격을 대신할 수 없다. D:의 시작 여유는 114 GB였다. C:는 약 185 GB가 남았으나 20% 디스크 보호선 위의 생성 가능 공간은 약 33 GB로, 이전 동일 규모의 실측 42.93 GB보다 작았다. 네트워크 볼륨은 로컬 전용 시험 조건에 맞지 않는다. 현재 후보 retained-full은 **미실행 1건**이다. 새 전용 로컬 볼륨에서 `python -m awqm.scale_validation retained-full --output <새 경로>`로 재현한다.
- **T06~07**은 다섯 메뉴·민감 필터 권한, 10개 인증 세션의 조회 및 새 관측 표시, HTTPS/WSS, 로그아웃과 보고서 다운로드를 검사한다. 1회 수집·실제 60초 일정·동시 브라우저는 각각 측정한다.
- **T08**은 GitHub-hosted Windows에서 단일 설치·기존 설치 실행·업데이트·롤백·SCM·DPAPI를 검사한다. 사내 Windows 11 대상 PC의 실행·재부팅 복구, 실제 WLC/AAA/CLI 필드 및 실제 경과 72시간의 세 인수군은 `owner_validation_pending`이다.
- **G1**은 조건부 CLI 필드·RF01/02 정책 승인이 남았다. **G2**는 구현·회귀 근거를 확보한 범위에 한해 평가한다. **G3/G4**에는 대상 Windows 11·72시간·용량 등 독립 게이트가 남고, **G5**는 사용자 현장 승인이다.

## 재현과 후보 증거

최종 구현 커밋 `d206020`의 Windows 로컬 전체 회귀는 **745건 실행, 744건 통과, 비Windows 전용 DPAPI 1건 건너뜀, 실패·오류 0건**이었다(107.346초). 원본 로그 SHA-256은 `563ff200001dc9588337481b3bcd33cc774d05214afe0192ddd102ad7e7202fd`이다. 다음 문서 커밋에서 같은 구현을 패키징하며, 해당 실행의 정확한 소스 SHA·설치 파일 해시·CI 주소는 생성한 보고서 마지막에 기록된다.

중간 통합 커밋 `32f956d63596eecacf18d3b97b574f3aa8d7d42c`은 Windows CI 6개 작업을 모두 통과했다. 이후 과거 시점·보고서 큐·인증서 경고가 추가되어 최종 판정은 새 커밋의 별도 실행 결과를 사용한다. 호스팅에서 표준 사용자의 업그레이드 기준은 v0.47.0, 보호 서비스의 기존 프로그램 기준은 v0.42.0이다. 실제 Windows 11에서 v0.50.7 → 후보 업그레이드는 별도 인수 항목이다. [중간 통합 CI](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46687574150)

개발 PC에서 3회 교차 수집 시험은 225.186초 동안 필수 RF 값·WLC·시각이 SQLite에 일치한 12,000/12,000 슬롯을 기록했다. 건너뛴 예약과 미확인 발행은 각각 0건, 수집 관측부터 DB 발행까지의 P95 상한은 2.050초였다. 유효 행 검증과 후보 환경의 네 가지 해시 대조는 `27fa441`에서 추가했다. 별도 SQLite 생애주기 시험에서는 3,840개 샘플의 중단 복구·집계·백업·복원을 확인했다. 이 숫자는 개발자 합성 시험 결과다.

소스 루트에서 `python -m unittest discover -s tests -v`를 실행한다. 합성 시험은 `python -m awqm.scale_validation`의 `capacity`, `cadence`, `https`, `retained`, `lifecycle`에 각각 새 `--output` 경로를 지정한다. 브라우저는 고정된 별도 환경에서 `python -m tools.browser_validation`, `python -m tools.browser_device_validation`, `python -m tools.browser_load_validation --active-collection`에 각각 `--output`을 지정한다. 준비 순서·예상 결과 파일·공간 기준은 [검증 안내](VALIDATION.md)에 있다.

후보별 전체 소스 SHA와 단일 EXE SHA-256은 동일 실행의 **AWQM-candidate-evidence/candidate.json**에 기록한다. 이 파일은 **AWQM-unified-installer/AWQM.exe**, **build-sbom.cdx.json**, **native-runtime.json**, **BUILD-DEPENDENCIES.txt** 각각의 SHA-256을 연결한다. SBOM은 Python 빌드 환경과 확인된 네이티브 런타임 범위다. GitHub Actions 아티팩트 ZIP의 다이제스트는 EXE 다이제스트와 별개다. [기능 브랜치 Windows 검증 실행](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/workflows/windows-build.yml?query=branch%3Afeature%2Funified-launcher)
