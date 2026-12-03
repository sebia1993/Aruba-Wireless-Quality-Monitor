# 로컬 진단과 체크표

`python -m unittest discover -s tests -p test_recent_capture.py -v`와 `python -m unittest discover -s tests -p test_local_capture.py -v`로 최근 원문 보관 한도·불변 스냅샷·열람 grant와 세션 폐기를 확인한다. 이어서 `python -m tools.browser_device_validation --output "$evidence/device.json"`으로 합성 장비에서 정밀 진단을 켜지 않은 일반 점검 원문 열람·닫기·새로고침·점검 중지 후 재열람, 고정 스냅샷 전환, 전체 WLC 검색과 명시적 정밀 추가 명령 경로를 재생한다. 원문 열람으로 SSH 조회가 추가되지 않는지, 계정·장비 변경·삭제·키 불일치·서비스 전환 뒤 이전 캡처를 읽을 수 없는지, 체크표에 셀 값이나 식별자가 없는지 확인한다.

현장에서는 비식별 체크표의 버전·명령·파싱 코드·표별 행 유무를 사용한다. 원문과 실제 운영 수치는 현장 PC 안에 둔다. [로컬 진단 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#local-diagnostics)
