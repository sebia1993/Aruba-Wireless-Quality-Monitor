# 일반 점검의 최근 원문과 실시간 관측

1. `python -m unittest discover -s tests -p test_recent_capture.py -v`와 `test_local_capture.py`로 보관 한도·고정 스냅샷·탭별 권한, 유효 요청의 인증과 삭제된 요청 형식의 거절을 확인한다. `test_private_bss_totals.py`로 같은 수신의 행별 합계와 장비 보고 수치, 20자리 십진 문자열, 일반 진단과의 분리를 확인한다.
2. `python -m tools.browser_device_validation --output "$evidence/device.json"`으로 일반 점검 뒤 원문 열기·닫기·다시 열기, 명시적 최신 전환과 이전 권한 폐기를 재생한다. ② 접힌 줄의 검색·원래 줄번호·전체 펼치기, ③ 블록·셀·표 내부 스크롤, 바깥 클릭과 키보드를 확인한다. BSS 경고의 합계는 전체 응답 기준이며 검색·페이지 변경 후에도 그대로여야 한다.
3. `test_local_observation_filters.py`와 `test_local_observation_search.py`로 Radio 대역과 BSS 대역·정확 SSID 조건을 100행 경계 전후로 확인한다. 일반 관측 조회·원문 재열람의 추가 SSH 횟수는 0이다. 계정·장비·키 변경과 서비스 전환 뒤에는 이전 원문·권한을 읽을 수 없어야 한다.
4. 현장에서는 그 PC의 **실시간 관측 → 명령 결과 → 수집 원문 보기**에서 확인한다. 사내 원문·화면 캡처·운영 로그와 정확한 운영 수치는 현장 PC에 보관한다. [로컬 진단 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#local-diagnostics)
