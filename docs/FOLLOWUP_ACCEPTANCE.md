# 후속 인수 시험과 T04 정답 기록

원본 §10은 T04의 필수 조건과 합격률을 지정한다. 아래 11개 필수 판정은 그 조건을 재현하는 합성 입력과 기대 결과다. 혼합·경계 판정 28개에는 별도 분모를 쓴다. [원본 개발 명세서](https://drive.google.com/file/d/10uncOf1nGIjtJ_baNNvrIhMd221yCsV_/view)

**판정 코드 커밋 `9ef8dd6a5634da0157bc020e59ed7f270c53060a`에서 필수 11/11, 혼합·경계 28/28이 일치했다.** 금지한 판정이 있는 필수 7개와 혼합·경계 20개 중 오탐은 0개였다. 필수 기준은 100%, 추가 사례는 95% 이상, 핵심 오탐은 0건이다. 개별 회귀의 기존 단언도 모두 유지한다. [검증한 커밋](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/9ef8dd6a5634da0157bc020e59ed7f270c53060a)

### T04 필수 사례

| ID | 합성 입력 | 실제 결과와 일치한 정답 |
|---|---|---|
| M01 | 저속으로 계속 송신하는 단말, 정렬된 같은 SSID의 저하 단말 2대. 비교 불가능한 고송신 단말도 존재 | 단말 후보 RF01과 RF02 모두 관측, 간접·낮은 신뢰도. [코호트 판정](../tests/test_cause_candidates.py#L2293) |
| M02 | PHY 6 Mbps·낮은 Health를 유지하지만 송신 증가량은 0 | 단말 후보 없음. RF01·RF02 금지. [유휴 단말](../tests/test_cause_candidates.py#L2381) |
| M03 | Radio 점유율 90%. 30초간 단말 송신 증분 1,000/120/120, 전부 Health 90·SNR 32·180 Mbps, 재전송률 5% 유지 | 재개방한 SQLite 사건에는 RF04만 남았다. 비교 가능 단말 2대, 저하 0대. RF01·RF02·RF03 금지. 이번에 보강한 사례다. [같은 대역의 정상 단말군](../tests/test_cause_candidates.py#L2395) |
| M04 | 같은 채널을 쓰는 검증된 이웃이 간섭을 설명 | 이웃 후보 RF05, 외부 간섭 평가는 UNKNOWN. RF07 금지. [CCI](../tests/test_cause_candidates.py#L789) |
| M05 | 검증한 간섭 관측과 정렬된 구간, 확인한 Wi-Fi 이웃이 현상을 설명하지 못함 | RF07 외부 간섭 **의심**. [RF07](../tests/test_cause_candidates.py#L757) |
| M06 | 단말·재전송·CCI·관리 프레임·AP 증거의 도착 순서를 변경한 복합 사건 | 정확한 후보 집합 AP01/AP02/RF01/RF03/RF04/RF05/RF08. CCI가 설명하는 RF07 금지. [복합 원인](../tests/test_cause_candidates.py#L528) |
| M07 | 승인된 카운터 쌍의 전체 구간, 송신 전용 구간, 범위·Epoch가 바뀐 쌍 | 전체 구간 50%, 송신 전용은 tx, 범위가 바뀐 쌍은 미측정. 전용 값을 whole_interval로 분류하면 오탐이다. [Airtime 범위](../tests/test_station_validation.py#L176) |
| M08 | 이미 열린 사건에서 3회 연속 필수 RF 값 누락 | UNKNOWN, 사건 유지. NORMAL·RESOLVED 금지. [결측](../tests/test_foundation.py#L36) |
| M09 | 동일 D03 표에서 관리 프레임 카운터는 증가하지만 다른 카운터는 감소 | UNKNOWN, 초기화·감소 근거를 보존. RF08 금지. [카운터 경계](../tests/test_cause_candidates.py#L53) |
| M10 | 기준 구간에 비해 재전송이 증가하고 같은 시각의 비교 가능 단말 2대가 저하 | RF03, 낮은 신뢰도. [재전송](../tests/test_client_correlation.py#L27) |
| M11 | 지속 위험 뒤 정상화 기준을 충족한 세 개의 연속 유효 관측 | RESOLVED. [정상화](../tests/test_foundation.py#L28) |

### T04 추가 혼합·경계 사례

| ID | 실제 입력과 정답 | 일치 |
|---|---|---|
| B01~B12 | 간섭·Noise 등 경계와 범위 밖 값, 비유한 값, 시간 차, 잘린 이웃, Wi-Fi 설명, 구간 중첩을 검사했다. B01·02·04만 RF07이고 나머지 9개는 UNKNOWN이다. [RF07 표](../tests/test_labelled_cause_boundaries.py#L24) | 12/12 |
| B13~B20 | 관리 프레임 양의 증가, 무변화, 초기화, Epoch·출처·승인·Radio 대상·중첩 충돌을 비교했다. B13만 RF08이고 나머지 7개는 UNKNOWN이다. [RF08 표](../tests/test_labelled_cause_boundaries.py#L39) | 8/8 |
| B21~B24 | 60초 기준 구간의 상대 시각 차가 0/12/13/60초다. 앞 두 사례만 RF03을 유지했다. [기준 구간 정합](../tests/test_client_correlation.py#L46) | 4/4 |
| B25~B28 | 현재 비교 단말의 종료 시각이 송신 단말보다 각각 앞뒤로 0/6/7/12초씩 어긋난다. 전체 구간이 정렬되는 앞 두 사례만 RF03을 유지했다. [현재 구간 정합](../tests/test_client_correlation.py#L73) | 4/4 |

고정한 개발용 Python 환경에서 저장소 루트를 열고 `python tests/t04_evidence.py`를 실행한다. 결과 JSON에는 테스트 메서드의 전체 ID, 사례별 기대/실제 라벨, 금지 라벨과 오탐, 소스 SHA, 분석·시험 소스의 변경 여부가 들어 있다. 11개 메서드의 39개 명명된 판정을 각각 한 번만 센다. 지정한 사례 누락·중복, 원래 회귀 실패, 건너뜀은 합격 처리하지 않는다. 13개 코드 전체의 현장 분류 정확도나 정책 승인은 별도다. [채점 코드와 테스트 ID](../tests/t04_evidence.py)

### T01~T08 검증 경로

| 항목 | 기존 시험의 입력·결과와 재현 위치 | 남은 범위 |
|---|---|---|
| T01 CLI | 빈 표·불완전한 열·모호한 대상·부분 응답을 구분한다. [AOS8 표 진단](../tests/test_aos8.py#L33) · [공식 자료 기반 fixture](../tests/test_official_cli_parsers.py#L91) | C10·D10 MAC·D11·D12 상세·V02의 미확정 운영 필드는 명령별 보류 조건을 따른다. [계약표](CLI_VALIDATION.md) |
| T02 SSH·스케줄 | 루프백 SSH/호스트 키, 부분 실패·재접속 후 앵커, DB에 저장한 슬롯, 상한·재시작을 시험한다. [가상 SSH](../tests/test_ssh_validation.py#L5) · [부분 실패](../tests/test_worker.py#L50) · [보호 작업 원장](../tests/test_protected_job_flow.py#L84) · [슬롯 판정](../tests/test_scale_validation.py#L11) | 현장 부하와 사내 AAA는 사용자 인수다. |
| T03 클러스터 | Active/Standby 중복·잘못된 Down, 같은 Radio의 물리 소유 충돌, AP/WLC 생성 주체별 Counter Epoch를 검증한다. [클러스터](../tests/test_cluster.py#L48) · [대상 충돌](../tests/test_aos8.py#L101) · [Epoch](../tests/test_counter_epoch.py#L21) | 현장 AAC/UAC 전환과 AP-535 관측은 사용자 인수다. |
| T04 분석 | 위 M01~M11과 B01~B28을 서비스 평가기·합성 station/neighbor 입력·저장된 사건 또는 개별 판정기로 검사한다. | RF01/RF02의 수치 정책과 실측 필드 의미는 승인 대기다. |
| T05 DB | 실제 SQLite의 쓰기·재생·중단 복구와 대표 보존 기간별 조회를 검증한다. [중단 시점 재생](../tests/test_storage_lifecycle.py#L28) · [집계·백업·복원](../tests/test_lifecycle_validation.py#L7) · [장기 이력 조회](../tests/test_retained_validation.py#L6) | 32 Radio·879,360행 기준선과 4,000 Radio·109,920,000행 시험을 따로 판정한다. [전용 디스크 조건과 재현](VALIDATION.md) |
| T06 운영 UI | 5메뉴·검색·미수집·보고서, 이상 AP 100대를 포함한 수집 도중 10개 인증 브라우저의 조회·자동 화면 갱신을 검사한다. [화면 시험](../tools/browser_validation.py) · [동시 수집](../tools/browser_load_validation.py#L177) | 해상도·배율·테마 조합별 실행 결과는 해당 후보의 Chromium 기록을 사용한다. |
| T07 보안 | HTTPS 인증·직접 내보내기, 큐 결과의 세션 격리·일회 다운로드·만료, 실제 루프백 SSH 키 고정을 시험한다. [HTTPS](../tests/test_diagnostic_web.py) · [세션 격리](../tests/test_report_jobs.py#L33) · [만료](../tests/test_report_jobs.py#L86) | 관리자 재인증과 역할 회수는 해당 후보의 FUP-01 결과를 사용한다. 사내 CA/AAA는 사용자 인수다. |
| T08 Windows | 단일 EXE, 표준 사용자 설치·재실행·이전 설치 업그레이드, Windows SCM/롤백을 호스팅 Windows에서 시험한다. [표준 사용자](../tools/hosted_standard_user_validation.ps1) · [대상 PC 검증](../tools/windows11_installer_validation.py#L63) | 대상 Windows 11의 실제 재부팅·v0.50.7 업그레이드와 실제 72시간 운전은 사용자 인수다. |

이 표에서 기준선의 실행 결과를 인용할 때는 SHA `256719950fc36ad7d97bd5bbdcd75659861cc2b5`의 6/6 CI와 연결한다. 그 후보에서 단위 시험은 745개 중 744개가 통과했고 비 Windows 전용 DPAPI 1개를 건너뛰었다. 후속 후보의 전체 CI와 설치 파일은 해당 SHA의 후보 식별 기록으로 확인한다. [기준선 CI](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46691527235) · [기준선 보고서](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/256719950fc36ad7d97bd5bbdcd75659861cc2b5/docs/REMAINING_DEVELOPMENT_REPORT_KO.md)
