# 웹 권한과 보고서

`python -m unittest discover -s tests -p test_report_session_scope.py -v`로 역할·세션·만료가 직접 다운로드와 대기열 결과 양쪽에 적용되는지 확인한다. 테스트는 승인된 세션과 거부돼야 할 세션을 따로 구성한다.

브라우저와 HTTP 경계가 함께 바뀌었으면 합성 환경에서 `python -m tools.browser_validation --output "$evidence/web" --display-channels chrome msedge`를 사용한다. 표시 배율 검증에는 실제 Chrome·Edge가 필요하다. 동시 세션·수집 타이밍 변경은 기능 맵의 active-collection 검증도 선택한다. 보고서 파일 내용, 권한 판정, 화면 표시를 개별 결과로 남긴다. [운영자 웹 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#web-authorization)
