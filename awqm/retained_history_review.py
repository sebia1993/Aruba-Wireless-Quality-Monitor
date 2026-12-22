"""Read-only operator history projection for a quiescent, owner-selected copy.

This is a candidate helper, not a shipping HTTP endpoint. The caller must
establish the approved owner scope and keep its writer/control lease held.
Free text, device identities, actor data and raw evidence are never returned.
The time field is the archive row creation (recording) time, not a device event time.
"""
from contextlib import closing
import math
from pathlib import Path
import sqlite3
import stat
from time import monotonic

from .data_reset_fence import require_startup_clear
from .uninstall_scope import owned_file

_FILE = "data/core.db"
_TABLE = "reset_retained_actions"
_COLUMNS = "kind request_id scope target action actor note created details".split()
_KIND = {"hang": "hang_action", "rf": "rf_review"}
_CATEGORY = frozenset(("REPORT","CONFIRM_IMPACT","MITIGATION","RETEST","CLOSE",
                       "supported","not_supported","inconclusive"))


class RetainedHistoryUnavailable(ValueError):
    pass


def _identity(path):
    item = path.lstat()
    if (not stat.S_ISREG(item.st_mode) or item.st_nlink != 1
            or getattr(item, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise RetainedHistoryUnavailable()
    return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns


def retained_history(root, group, *, authorized):
    if group != "actions" or not callable(authorized):
        raise RetainedHistoryUnavailable()
    root = Path(root)

    def admitted():
        return authorized() is True

    def closed():
        return all(owned_file(root, _FILE+s) is None for s in ("-wal","-shm","-journal"))

    try:
        if not admitted():
            raise RetainedHistoryUnavailable()
        require_startup_clear(root)
        # The root and every parent are validated by owned_file, even if
        # the database itself is missing. Unknown sidecars are never ignored.
        path = owned_file(root, _FILE)
        if not closed():
            raise RetainedHistoryUnavailable()
        if path is None:
            require_startup_clear(root)
            if not admitted() or owned_file(root, _FILE) is not None or not closed():
                raise RetainedHistoryUnavailable()
            return {"records": [], "more": False}
        before = _identity(path)
        if not admitted():
            raise RetainedHistoryUnavailable()
        deadline = monotonic() + 1
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True, timeout=0)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.set_progress_handler(lambda: int(monotonic() >= deadline or not admitted()), 1000)
            kind = db.execute("SELECT type FROM pragma_table_list WHERE schema='main' AND name=?",
                              (_TABLE,)).fetchall()
            if not kind:
                rows = []
            else:
                if kind != [("table",)]:
                    raise RetainedHistoryUnavailable()
                cols = db.execute("SELECT name,hidden FROM pragma_table_xinfo(?,'main')",
                                  (_TABLE,)).fetchall()
                if cols != [(col,0) for col in _COLUMNS]:
                    raise RetainedHistoryUnavailable()
                rows = db.execute("SELECT kind,action,created FROM main.reset_retained_actions "
                                  "WHERE kind IN ('hang','rf') ORDER BY created DESC,request_id LIMIT 51").fetchall()
        require_startup_clear(root)
        if (owned_file(root, _FILE) != path or _identity(path) != before
                or not closed() or not admitted()):
            raise RetainedHistoryUnavailable()
        return {"records": [
            {"kind": _KIND[k],
             "category": c if type(c) is str and c in _CATEGORY else None,
             "at": int(t) if type(t) in (int,float) and math.isfinite(t) and 0<t<253402214399 else None}
            for k,c,t in rows[:50] if type(k) is str and k in _KIND],
            "more": len(rows)>50}
    except (OSError,ValueError,OverflowError,sqlite3.Error):
        raise RetainedHistoryUnavailable() from None
