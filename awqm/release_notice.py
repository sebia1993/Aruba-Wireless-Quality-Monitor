"""Version receipts for the three-line dashboard notice, scoped to an operator."""
from . import __version__

# The last release before the dashboard kept version receipts.
LEGACY_VERSION = "1.0.39"
CHANGES = (
    "실시간 RF 관측에서 AP 표시 개수를 고르고, 수치가 바뀌어도 같은 행을 계속 볼 수 있습니다.",
    "Windows 트레이에서 수집을 멈추거나 재개하고 미니 위젯으로 상태를 확인할 수 있습니다.",
    "데이터 관리에서 로컬 Radio 원시 이력 보관 기간을 7일, 14일 또는 30일로 설정할 수 있습니다.",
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
