"""Version receipts for the three-line dashboard notice, scoped to an operator."""
from . import __version__

# The last release before the dashboard kept version receipts.
LEGACY_VERSION = "1.0.39"
CHANGES = (
    "클러스터 안에서 선택한 AP를 비교하거나 일괄 고정하고 CSV로 저장할 수 있습니다.",
    "시간대별 조회에서 AP의 당시 이름과 현재 이름을 함께 표시하고 단말 0대와 미측정을 구분합니다.",
    "저장 공간이 부족할 때 수집을 다시 시작할 수 있는 조건을 안내합니다.",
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
