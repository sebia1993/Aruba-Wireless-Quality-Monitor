"""Version receipts for the three-line dashboard notice, scoped to an operator."""
from . import __version__

# The last release before the dashboard kept version receipts.
LEGACY_VERSION = "1.0.39"
CHANGES = (
    "데스크톱 점검 시작 시 이력 저장소가 잠시 잠겨 있으면 한 번 더 확인합니다.",
    "점검을 시작할 수 없으면 화면 상단에 원인과 해결 방법을 표시합니다.",
    "업데이트할 때 실행 중인 데스크톱 앱이 5초 안에 종료되지 않으면 강제로 종료합니다.",
)


def prepare(db, legacy, version=__version__):
    db.execute("CREATE TABLE IF NOT EXISTS dashboard_versions (scope TEXT PRIMARY KEY, version TEXT NOT NULL)")
    db.execute("INSERT OR IGNORE INTO dashboard_versions VALUES('',?)", (LEGACY_VERSION if legacy else version,))


def claim(db, scope, version=__version__):
    """Caller owns the transaction. Never re-arm a notice after a downgrade."""
    previous = db.execute("SELECT version FROM dashboard_versions WHERE scope IN (?, '') "
                          "ORDER BY scope DESC LIMIT 1", (scope,)).fetchone()[0]
    current_parts = tuple(map(int, version.split(".")))
    previous_parts = tuple(map(int, previous.split(".")))
    if current_parts < previous_parts:
        return {"version": version, "changes": []}
    db.execute("INSERT INTO dashboard_versions VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET version=excluded.version "
               "WHERE dashboard_versions.version<>excluded.version", (scope, version))
    return {"version": version, "changes": list(CHANGES) if current_parts > previous_parts else []}
