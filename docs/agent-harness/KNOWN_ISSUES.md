# 확인된 문제와 인수 공백

2026-12-03 독립 검토에서 두 행과 불일치 합계 3을 같은 SQLite DB에 적용했다. RF 값을 바꾼 후속 실패에서도 신규 쓰기 0건, 이전 최신값·시각·이력 보존을 확인했다. 합계를 2로 복구한 대조군은 새 값을 저장했다. 현 후보의 이 제보는 `UNPROVEN`, 조사 범위의 결론은 `no verified findings`이다. [검증 경로](FEATURE_MAP.md#observation-integrity)

| 대상 | 상태 | 다음 담당·증거 |
|---|---|---|
| ArubaOS 8.10.0.24 실장비, AAA, 현장 Windows 11 설치·재부팅과 72시간 운영 | FIELD_UNVERIFIED | 사용자. [현장 기준](../FIELD_VALIDATION.md)에서 승인된 환경과 비식별 결과로 판정한다. |
| 도구별 스킬 자동 발견/선택 | 제품·버전별 검증 항목 | 재개 시 실제 registry와 새 세션 결과를 확인한다. 문서상 경로로 성공을 추정하지 않는다. |

1.0.9의 불완전 peer 식별과 부분 수집, 1.0.10~1.0.13의 반복 머리글·범례·열 너비·최종 Radio 합계는 기준 main에 포함된 회귀 보호 대상이다. [peer 테스트](../../tests/test_engine_peer_identity.py) · [구간 합계 테스트](../../tests/test_cli_table_selection.py) · [미확정 행 테스트](../../tests/test_local_row_preview.py)
