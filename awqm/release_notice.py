"""Version receipts for the three-line dashboard notice, scoped to an operator."""
from . import __version__

# The last release before the dashboard kept version receipts.
LEGACY_VERSION = "1.0.39"
CHANGES = (
    "다음 수집을 기다리는 동안 관측 요약에 검증된 AP·Radio 수와 최근 수집 시각을 표시합니다.",
    "일부 WLC만 집계된 경우 집계 범위를 표시하고 첫 수집 대기와 지연·실패를 구분합니다.",
    "비업무 시간에도 AP 신원이 유효한 동안 수집한 Radio 이력을 저장합니다.",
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
