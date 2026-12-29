# AWQM 클러스터 현황과 AP 목록 시각화 작업지시서

기준은 sebia1993/Aruba-Wireless-Quality-Monitor의 58bacb86 (v1.0.75)이다. 기존 개발 폴더의 변경을 보존하고 별도 검토 브랜치에서만 진행한다. main 병합, 새 버전, 태그, 배포와 운영 장비 연결은 제외한다.

## 문제와 목표

- 전체 요약은 확인 필요와 판단 불가 대수를 숫자로만 표시한다. AP 수가 많은 클러스터에서는 작은 차이를 비교하기 어렵고 확인 사유를 찾으려면 하나씩 열어야 한다. 두 열을 인접하게 두고 같은 대수 척도와 대표 사유별 대수를 표시한다. 큰 수를 합쳐서 전체 AP 수로 보이게 하지 않는다.
- 선택한 클러스터에서 대표 AP 3대의 주의 지표, 목록의 서로 다른 대역과 측정 시각을 읽기 어렵다. 대표 사유와 해당 Radio의 수치에만 0~100% 막대를 붙인다. 미리보기와 목록에서 같은 원칙을 쓴다. 기존 ‘보기’는 ‘대역별 수치’로 구체화한다. 관측된 0%, 자료 부족, 음수 dBm, 같은 대역의 다른 Radio를 구분한다.
- 과거와 최근 측정값 비교 계획은 [RF 비교 작업지시서](VISUAL_RF_COMPARISON_1075.md)에 둔다.

## 기술 및 변경 경계

기존 HTML, CSS, JavaScript와 네이티브 progress를 쓴다. 숫자와 상태 문구를 그대로 제공하고 중복 낭독을 막는다. 현재 화면에 주어진 수치의 길이 비교에 한정하므로 확대 차트, 관계도, 대량 좌표 렌더링, 3D 시점이나 모션 시퀀스를 위한 추가 패키지와 CDN은 필요하지 않다. 애니메이션, 새 이벤트 루프, 네트워크 요청, 위치 추정과 장비 세션을 추가하지 않는다.

1. awqm/ap_cluster_summary.py의 범위별 집계와 awqm/static/diagnostic.js의 기존 렌더링, diagnostic-dom.js의 갱신·대역 매핑을 대조한다. 미확인이나 소속이 만료된 자료를 0으로 대체하지 않는다. 기존 클러스터 선택 대상, 검색, 정렬, 권한, 설정과 설치 형식을 보존한다.
2. tools/ui3_mm_overview_parent.py, tools/ui3_desktop_investigation.py와 기존 브라우저 검사로 서버 수치, 표시, 키보드 탐색과 접기 동작을 확인한다.
3. awqm/static/diagnostic.js, diagnostic.css, unified.css에서 화면을 구성한다. 1366×768에서 AP 4행 가시성을 유지하고 모바일, 큰 글씨, 밝은·어두운 테마에 대응한다.
4. 변경 전과 통합본을 동일 합성 입력으로 실행한다. 선택 범위와 행 수, 새로고침, 빈 상태, 오류, 재진입, 외부 요청 및 화면 넘침을 확인한다. 기존 windows-build.yml의 6개 작업과 테스트, 패키지, 설치 및 브라우저 근거를 최종 후보 커밋별로 기록한다. 합성 결과와 현장 인수는 구분한다.

## 작업 검증

macOS의 Python 3.13과 Chromium 159에서 로컬 서버와 합성 자료만 사용했다.

| 항목 | 결과 | 확인 내용 |
|---|---|---|
| 클러스터 비교 | 통과 | tools.ui3_mm_overview_parent에서 640·608대의 그룹, 확인 필요 2·1대, 판단 불가 각 4대와 동일 척도 4를 대조했다. Enter로 선택한 그룹의 AP 수와 WLC 범위를 확인했다. |
| AP 목록과 선택 | 통과 | tools.ui3_desktop_investigation에서 2.4GHz 21%·39%와 5GHz 88%·2%를 확인했다. tools.ui3_ap_list_density에서 1366×768 기준 네 번째 행 아래쪽이 720px이며 펼침, 필터와 키보드 이동을 확인했다. |
| 현황과 대규모 목록 | 통과 | tools.overview_review_browser, ui3_overview_regions, ui3_quality_entry, ui3_ap_incident_noc_baseline, ui3_ap_incident_large 통과. 합성 AP 2,000대에서 확인 필요 32대, 목록 25+7, NOC 12+12+8, 추가 장비 요청 0건을 확인했다. |
| 화면 전환과 모바일 | 실패 후 수정·통과 | 새 모바일 표에서 고정 행 높이와 겹치는 문제를 수정했다. 320~1440px 12개 너비로 6개 화면의 가로·세로 넘침을 재검사했다. 390px의 대역별 수치 표시도 한 행 전체 너비를 사용한다. |
| 소스와 단위 검사 | 통과 | node --check, git diff --check와 클러스터·조회 범위·AP 미리보기·AP 집중 관찰 관련 단위 검사 82건 통과. |
| Windows | 커밋 후 별도 실행 | [검토 브랜치 실행 기록](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/workflows/windows-build.yml?query=branch%3Acodex%2Fawqm-visual-review-1075)의 동일 커밋과 설치 파일을 대조한다. 최종 결과는 검증한 소스를 유지하도록 작업지시서 사본에 기록한다. |
| 현장 | 미실행 | 실제 사내 WLC·무선 단말, 실물 터치 장치와 화면 낭독기, 72시간 연속 운용은 별도 인수 대상이다. |

### 통합 재검사

- 개인 표시 기준과 공통 확인 사유가 다르면 같은 수치에 서로 다른 색이 붙을 수 있었다. 펼친 대역 표에 한해 중립색으로 크기만 보여준다. 개인 설정과 실제 상태 판정은 유지했다. tools.ui3_desktop_investigation을 다시 실행해 같은 AP의 4개 값과 중립 표시를 대조했다.
- tools.ui3_mobile_observations와 tools.ui3_table_density는 기존 main과 최초 통합본에서 모두 기본 확인 필요 목록이 비어 실패했다. 기존 전체 AP 선택 도구를 호출하고, 현재의 행 간격 버튼을 이용해 글자 크기, 간격 및 재진입 검사를 다시 실행했다. 데스크톱·터치 모의·인증된 웹에서 통과했다.
- tools.ui3_observation_scope, ui3_applied_filters, ui3_observation_regressions, ui3_incident_rf_filters, ui3_operator_maintenance, regular_connection_browser를 통해 선택 범위, 권한, 이전 필터, 새로고침과 일시정지 후 재진입 경로를 확인했다. 수정 전 후보의 Windows 실행은 중단하고 수정한 통합 커밋으로 전체 검증을 다시 실행한다.

### Windows에서 발견한 설정 초기화 문제

[Windows 실행 52633825201](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/52633825201)에서 전체 알림을 선택해도 저장 전 변경 안내가 나타나지 않았다. 같은 브라우저 검사에서 최초 장비 조회 응답을 보류하니 저장된 값을 읽기 전에 체크박스가 활성화됐고, 이때 체크한 값은 응답 후 사라졌다. awqm/static/devices.html과 devices.js에서 초기 조회와 저장 중에 편집을 잠그고, 현재 저장값을 적용한 뒤 편집할 수 있도록 한다. tools/settings_ap_popup_readiness_browser.py에서 초기 조회를 보류하고, 응답 후에는 편집·저장 실패·취소·재시도와 재실행 후 값을 검증한다. 알림 정책·저장 방식·자동 수집에 변화가 없어야 한다.

수정 전 조회 지연 검사에서 실패를 확인했다. 수정 후 로컬에서 같은 검사를 3회 통과했고 설정 초안, 수집 주기, 개인 기준 브라우저 검사와 관련 단위 테스트 87개도 통과했다. Windows 최종 결과는 아래 검증 사본에 기록한다.
