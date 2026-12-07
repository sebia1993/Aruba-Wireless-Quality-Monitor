"""RF repository backed by the owning AWQM Store, not a shared/global database."""
from .cluster import MEMBERSHIP_MAX_AGE
from .rf_history import RawHistory
from .rf_identity import Generations
from .rf_membership import Ledger, discover
from .rf_metrics import INTERVAL_PAD, rankings
from .rf_observations import observations
from .rf_rollup import Rollups

RF_SCHEMA=1


class RFStore:
    def __init__(self,store):
        self.store=store
        self.path=store.root/"core.db"

    def _available(self, db):
        row=db.execute("SELECT value FROM metadata WHERE key='rf_cluster_schema'").fetchone()
        if row is None:
            return False
        if row[0]!=str(RF_SCHEMA):
            raise ValueError("unsupported cluster RF schema")
        return True

    def initialize(self):
        """Idempotent additive migration; don't attribute existing samples retroactively."""
        with self.store.lock, self.store._db(self.path) as db:
            db.execute("SAVEPOINT rf_migrate")
            try:
                if not self._available(db):
                    Ledger(db)
                    Generations(db)
                    Rollups(RawHistory(db))
                    db.execute("INSERT INTO metadata VALUES(?,?)",("rf_cluster_schema",str(RF_SCHEMA)))
            except BaseException:
                db.execute("ROLLBACK TO rf_migrate")
                raise
            finally:
                db.execute("RELEASE rf_migrate")

    def generations(self, verified_identities):
        """Use verified, opaque registration evidence before projecting observations."""
        self.initialize()
        with self.store.lock, self.store._db(self.path) as db:
            return Generations(db,initialize=False).reconcile(verified_identities)

    def ingest(self, *, targets,instances,frames,snapshots,now,aliases=None,labels=None,
               retired=(),identity_only=(),site="default"):
        """The existing collection coordinator supplies verified instance IDs."""
        if set(targets)!=set(instances) or len(set(instances.values()))!=len(instances):
            raise ValueError("missing or duplicate controller generation")
        generation_targets={instances[k]:v for k,v in targets.items()}
        evidence=discover(generation_targets,{instances[k]:v for k,v in frames.items() if k in instances},
                          now,{instances[k]:v for k,v in (aliases or {}).items()})
        self.initialize()
        with self.store.lock, self.store._db(self.path) as db:
            db.execute("SAVEPOINT rf_ingest")
            try:
                ledger=Ledger(db,initialize=False)
                groups,ambiguous=ledger.reconcile(evidence.groups,labels,departed=retired)
                # Permit identified members without recent membership replies
                # only while other fresh evidence confirms their known grouping.
                latest=self._current(db)
                unsafe=evidence.conflicting.union(*map(set,ambiguous))
                trusted={gid:{m for m in v["members"] if m not in unsafe}
                         for gid,v in latest.items() if v["last_at"]<=now<=v["last_at"]+MEMBERSHIP_MAX_AGE}
                # Current unconfirmed/expired groups never lend history to new samples.
                samples,withheld=observations(trusted,snapshots,instances,ledger.at,site=site,identity_only=identity_only)
                saved=RawHistory(db,initialize=False).save(samples,membership_at=ledger.at)
                result={"groups_confirmed":len(groups),"withheld_observations":len(withheld),
                        "ambiguous_groups":len(ambiguous),"unknown_members":len(evidence.unconfirmed),**saved}
            except BaseException:
                db.execute("ROLLBACK TO rf_ingest")
                raise
            finally:
                db.execute("RELEASE rf_ingest")
        return result

    @staticmethod
    def _current(db):
        result={}
        for gid,label,last,controller in db.execute("""
            SELECT g.id,g.label,g.last_at,m.controller FROM rf_group_v1 g
            LEFT JOIN rf_membership_v1 m ON m.group_id=g.id AND m.end_at IS NULL
            ORDER BY g.label,g.id,m.controller
        """):
            item=result.setdefault(gid,{"group":gid,"label":label,"last_at":last,"members":[]})
            if controller is not None:
                item["members"].append(controller)
        return result

    def groups(self, *, allowed_groups):
        """Leave device-generation internals out of this display projection."""
        allowed=frozenset(allowed_groups)
        with self.store.lock, self.store._db(self.path) as db:
            if not self._available(db):
                return []
            return [{"group":key,"label":v["label"],"last_at":v["last_at"],"members":len(v["members"])}
                    for key,v in self._current(db).items() if key in allowed]

    def build_bucket(self, *, group,band,bucket,step,watermark):
        with self.store.lock,self.store._db(self.path) as db:
            if not self._available(db):
                return False
            return Rollups(RawHistory(db,initialize=False),initialize=False).build(
                group=group,band=band,bucket=bucket,step=step,watermark=watermark)

    def rank(self, *, group,allowed_groups,band,start,end,max_step=3600,**options):
        """No implicit 'all groups'; caller provides authorized groups for this store."""
        if group not in allowed_groups:
            raise ValueError("RF group unavailable")
        with self.store.lock,self.store._db(self.path) as db:
            if not self._available(db) or not db.execute("SELECT 1 FROM rf_group_v1 WHERE id=?",(group,)).fetchone():
                raise ValueError("RF group unavailable")
            all_rows=Rollups(RawHistory(db,initialize=False),initialize=False).read(
                group=group,band=band,start=start-INTERVAL_PAD,end=end+INTERVAL_PAD,max_step=max_step)
            return rankings(all_rows,group=group,band=band,start=start,end=end,**options)
