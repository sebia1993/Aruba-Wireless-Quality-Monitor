# 프로젝트 6 · 품질 장애 AP 요약 및 임시 단말 사용량

- 독립 작업 브랜치: `feature/awqm-ap-summary-client-usage-c`. 시작 기준 `797ef769de84cc16a89e0233c6e22ab56bbeffd1`.
- 품질 장애 목록의 AP 이름은 현재 AP 요약으로 연다. Radio별 사용률/간섭률과 최근 확인 SSID를 읽지만 기존 AP 상세, 장애 이력 상세 및 별표 집중 관측 흐름은 유지한다.
- 전체 association 표를 기존 규칙으로 중복 제거하고, 동일 SSH 연결에서 시한 내 확인된 인벤토리·AAC·BSS에 귀속될 때만 SSID의 고유 단말 수를 제공한다. 다른 활성 소유자, 일부 조회·충돌·누락 상황에서는 단정하지 않는다. BSS별 숫자를 합산하지 않는다.
- Desktop 호스트에서는 이미 확인 중인 같은 AP를 재사용하거나 명시적으로 선택 AP의 임시 관측을 시작한다. 300초 시한, 최소 60초 및 기존 정기 스케줄·CPU/명령 예산, 동시 한도와 취소 소유권을 유지한다. 기본 화면, 다시 열기·탭 진입 및 닫기는 새 장비 명령을 예약하지 않는다.
- 현재 AP에서 수집한 유효한 연속 64비트 카운터만 서버에서 정수 차감한다. 누적 합계는 10진 문자열로 보내고, 측정 경과 초에 대한 평균 속도를 별도로 표시한다. 앱 프로세스 내 관측으로 한정하며 원시 주소, 계정, 원문 및 영구 사용량을 저장하거나 전송하지 않는다. Service는 SSID 현장 원문과 단말 상세가 노출되지 않는다.
- 현장의 Tx_Bytes/Rx_Bytes 열 존재는 사용자 확인이다. 실제 값 증가량과 방향은 현장 미검증으로 취급하고 송수신 합계만 표시한다. 실장비 접속·설정 변경 및 현장 원문 수집은 하지 않았다.

## 재개 및 배포 게이트

- 합성 단위 시험: `python -m unittest discover -s tests` 및 `test_ap_usage_host`, `test_ap_usage_lease`, `test_ap_client_usage`.
- Chromium: `python -m tools.ui3_incident_ap_usage_validation`와 기존 AP detail/Aruba replay 시험. 실제 Windows 여부는 Windows 전체 검증 링크로 분리해서 남긴다.
- 후보와 병합본 각각의 정확한 SHA에서 Windows 6/6이 확인되기 전에는 완료 또는 공식 배포로 보고하지 않는다. 병합·정식 릴리즈·메일은 해당 검증 통과 이후에만 처리한다.
