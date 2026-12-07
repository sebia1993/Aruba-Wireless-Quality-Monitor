"""Persistent controller generations independent of reusable display slots."""
from uuid import uuid4


class Generations:
    def __init__(self,db,*,initialize=True):
        self.db=db
        if initialize:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS rf_generations_v1 (
                    slot TEXT PRIMARY KEY, proof_key TEXT NOT NULL, generation TEXT NOT NULL UNIQUE
                ) WITHOUT ROWID
            """)

    def reconcile(self, trusted):
        """trusted maps slots to opaque proven registration+device identity keys.

        Missing evidence means unknown, not a deletion or identity change.
        The caller invokes forget only for a verified registration removal.
        Never pass credentials, addresses, or raw fingerprints into proof_key.
        """
        result={}
        retired=set()
        self.db.execute("SAVEPOINT rf_generation")
        try:
            for slot,key in trusted.items():
                if not isinstance(slot,str) or not slot or not isinstance(key,str) or not key:
                    raise ValueError("invalid trusted identity")
                previous=self.db.execute("SELECT proof_key,generation FROM rf_generations_v1 WHERE slot=?",
                                         (slot,)).fetchone()
                if previous is not None and previous[0]==key:
                    result[slot]=previous[1]
                    continue
                if previous is not None:
                    retired.add(previous[1])
                gid=str(uuid4())
                self.db.execute("""
                    INSERT INTO rf_generations_v1 VALUES(?,?,?)
                    ON CONFLICT(slot) DO UPDATE SET proof_key=excluded.proof_key,generation=excluded.generation
                """,(slot,key,gid))
                result[slot]=gid
        except BaseException:
            self.db.execute("ROLLBACK TO rf_generation")
            raise
        finally:
            self.db.execute("RELEASE rf_generation")
        return result,retired

    def forget(self, slot):
        """Forget only the active registration; keep the former history intact."""
        with self.db:
            old=self.db.execute("DELETE FROM rf_generations_v1 WHERE slot=? RETURNING generation",
                                (slot,)).fetchone()
        return old[0] if old else None
