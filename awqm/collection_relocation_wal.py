"""Two-phase WAL receipts for private Desktop collection relocation.

Review only reads filesystem bytes. Checkpointing is an approved maintenance
action under the same exclusive owner/metadata gate as the eventual copy.
It never unlinks SQLite sidecars, guesses when a writer is closed, or changes
the persistent location selection.
"""
from dataclasses import dataclass
from contextlib import closing
import sqlite3

from .storage_locations import _collection_file_proof, _collection_leaf, _directory

_MAX_ENTRIES=10000
_WAL_SUFFIXES=("-wal","-shm")


@dataclass(frozen=True,slots=True,repr=False)
class WalCollectionReview:
    root: object
    identity: tuple
    files: tuple
    needs_checkpoint: tuple

    @property
    def total_bytes(self):
        return sum(file.size for file in self.files)


def inspect_wal_collection(root, *, allowed):
    if allowed() is not True:
        raise PermissionError("collection owner gate changed")
    root,identity=_directory(root)
    names=set()
    for item in root.iterdir():
        if len(names)>=_MAX_ENTRIES:
            raise ValueError("collection inventory exceeds bound")
        names.add(item.name)
    if "core.db" not in names or len({n.casefold() for n in names})!=len(names):
        raise ValueError("missing or ambiguous collection database")
    checkpoints=set()
    for name in names:
        if _collection_leaf(name):
            continue
        base=next((name.removesuffix(s) for s in _WAL_SUFFIXES if name.endswith(s)),None)
        if (base is None or base not in names or not base.endswith((".db",".sqlite3"))
                or not _collection_leaf(base)):
            raise ValueError("unknown collection member or rollback journal")
        if base=="investigation-history-v1.db":
            raise ValueError("read-only historical archive has unexpected sidecar")
        checkpoints.add(base)
    files=tuple(_collection_file_proof(root/name,quiescent=allowed) for name in sorted(names))
    if {x.name for x in root.iterdir()}!=names or _directory(root)[1]!=identity or allowed() is not True:
        raise ValueError("collection inventory changed during review")
    return WalCollectionReview(root,identity,files,tuple(sorted(checkpoints)))


def close_approved_wal(review, *, allowed):
    """Checkpoint already reviewed exact DB/WAL memberships if not busy.

    A caller must prevent every old reader/metadata writer from opening from
    before the first check through final immutable copy and pointer publish.
    A partial checkpoint is a valid original database, never a new selection.
    """
    if type(review) is not WalCollectionReview or allowed() is not True:
        raise PermissionError("approved exact WAL review required")
    if inspect_wal_collection(review.root,allowed=allowed)!=review:
        raise ValueError("reviewed collection files changed")
    current={f.name:f for f in review.files}
    for name in review.needs_checkpoint:
        if allowed() is not True or _directory(review.root)[1]!=review.identity:
            raise PermissionError("collection owner gate changed")
        existing={n for n in current if n==name or n.removesuffix("-wal").removesuffix("-shm")==name}
        if any(_collection_file_proof(review.root/n,quiescent=allowed)!=current[n] for n in existing):
            raise ValueError("reviewed checkpoint member changed")
        path=review.root/name
        with closing(sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,timeout=0.2)) as db:
            db.execute("PRAGMA busy_timeout=200")
            if db.execute("PRAGMA journal_mode").fetchone()!=("wal",):
                raise ValueError("SQLite WAL state changed")
            if name=="core.db" and db.execute("SELECT COUNT(*) FROM pending").fetchone()!=(0,):
                raise ValueError("pending collection records must be recovered")
            if allowed() is not True:
                raise PermissionError("collection owner gate changed")
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()!=(0,0,0):
                raise ValueError("SQLite checkpoint is busy or unconfirmed")
        # SQLite owns removal; neither zero-sized WAL nor an extant SHM is
        # permission to omit sidecars from the immutable copy. Track that a
        # completed, closed checkpoint may change only its own DB receipt.
        for entry in existing-{name}:
            if (review.root/entry).exists():
                raise ValueError("SQLite sidecar remains after checkpoint")
            current.pop(entry)
        current[name]=_collection_file_proof(review.root/name,quiescent=allowed)
    final=inspect_wal_collection(review.root,allowed=allowed)
    if final.identity!=review.identity or final.needs_checkpoint or final.files!=tuple(
            current[n] for n in sorted(current)):
        raise ValueError("database inventory changed during checkpoint")
    return final
