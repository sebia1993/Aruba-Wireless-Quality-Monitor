# 검증할 기능 선택

변경 내용이나 최초로 관찰한 차이에 맞춰 아래 카드 한 장에서 시작한다. 여러 경로가 얽히면 데이터가 넘어가는 지점의 카드도 읽는다. 준비 사항, CI job, 소스와 테스트 위치는 [FEATURE_MAP](../../../../../docs/agent-harness/FEATURE_MAP.md)에 모여 있다.

| 이번에 확인할 질문 | 카드 |
|---|---|
| SSH 응답이 끊기거나, ②에서 ③으로 옮길 때 열·행이 달라지는가? | [CLI 수집·파싱](cli-collection.md) |
| 일부 WLC가 실패했을 때 새 관측이나 과거 이력이 바뀌는가? | [관측 정합성](observation-integrity.md) |
| 원문 보기를 닫거나 계정을 바꿨는데 이전 내용이 보이는가? | [로컬 진단](local-diagnostics.md) |
| 웹 사용자나 세션이 바뀔 때 보고서 접근 결과가 달라지는가? | [웹 권한](web-authorization.md) |
| 데이터 보존·복원·조회 지연에 영향이 있는가? | [저장·성능](storage-performance.md) |
| 설치·업데이트·서비스 전환 또는 빌드 의존성이 바뀌는가? | [Windows 설치·서비스](windows-install-service.md) |
| RF 장애 후보가 다른 원인이나 증거 없이 표시되는가? | [RF·장애 후보](rf-incidents.md) |

명령은 후보 저장소 루트에서 실행한다. 파일 출력이 필요한 경우 PowerShell의 `$evidence`에 이번 시험을 위해 새로 만든 저장소 밖 디렉터리를 지정한다. 각 실행에는 새 하위 경로를 쓴다. `$app`은 동일 SHA 후보가 설치한 애플리케이션 EXE다. 실제 배포 EXE와 설치된 내부 EXE의 역할은 Windows 카드에서 확인한다.
