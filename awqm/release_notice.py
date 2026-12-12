"""Version receipts for the three-line dashboard notice, scoped to an operator."""
from . import __version__

# The last release before the dashboard kept version receipts.
LEGACY_VERSION = "1.0.39"
CHANGES = (
    "수집 설정에서 가볍게, 기본, 촘촘하게 중 하나를 골라 적용할 수 있습니다.",
    "서비스 관리자는 저장된 단말 MAC 접속 이력을 시간순으로 조회할 수 있습니다.",
    "대시보드가 새 버전의 주요 변경사항 세 가지를 한 번 표시합니다.",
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
