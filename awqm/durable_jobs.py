"""Transactional durable job receipts.

SQLite is independent from telemetry partitions. Job deadlines use epoch time,
not process-local monotonic time. A running job found at startup is failed with
unknown outcome and never replayed automatically. A still-valid queued job must
pass fresh target and safety checks before execution.
"""
import hashlib,hmac,json,secrets,sqlite3,time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import asdict,replace
from pathlib import Path
from threading import RLock
from .jobs import Jobs,Job,TERMINAL

class _QueueOperations:
    def get(self,*a):return self._apply(lambda q:q.get(*a))
    def pending(self,*a):return self._apply(lambda q:q.pending(*a))
    def defer(self,*a):return self._apply(lambda q:q.defer(*a))
    def start(self,*a):return self._apply(lambda q:q.start(*a))
    def finish(self,*a):return self._apply(lambda q:q.finish(*a))
    def cancel(self,*a):return self._apply(lambda q:q.cancel(*a))
    def list(self,*a):return self._apply(lambda q:q.list(*a))


class DurableJobs(_QueueOperations):
    def __init__(self,path,scope,now=None,limit=20,history_limit=500):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.scope=scope;self.limit=limit;self.history_limit=history_limit;self.lock=RLock()
        with self._db() as c:
            c.execute("CREATE TABLE IF NOT EXISTS queues(scope TEXT PRIMARY KEY,state TEXT NOT NULL)")
        now=time.time() if now is None else now
        def recover(q):
            for j in list(q.records.values()):
                if j.status=="running":q.finish(j.job_id,"failed","interrupted_outcome_unknown",now)
                elif j.status in ("queued","deferred"):q.defer(j.job_id,"restart_revalidate")
            q.pending(now)
        self._apply(recover)

    @contextmanager
    def _db(self):
        c=sqlite3.connect(self.path,timeout=5)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=FULL")
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:c.close()

    def _apply(self,fn):
        with self.lock,self._db() as c:
            q=Jobs(self.limit,self.history_limit)
            old=c.execute("SELECT state FROM queues WHERE scope=?",(self.scope,)).fetchone()
            if old:
                data=json.loads(old[0])
                if data.get("version")!=1:raise ValueError("unsupported queue schema")
                q.records=OrderedDict((j["job_id"],Job(**j)) for j in data["records"])
                q.requests=dict(data["requests"])
                q.active={(j.name,j.target):j.job_id for j in q.records.values() if j.status not in TERMINAL}
                if any(k not in q.records for k in q.requests.values()):
                    raise ValueError("invalid receipt index")
            result=fn(q)
            state=json.dumps({"version":1,"records":[asdict(j) for j in q.records.values()],
                              "requests":q.requests},ensure_ascii=False,allow_nan=False,separators=(",",":"))
            if not old or state!=old[0]:
                c.execute("INSERT INTO queues VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET state=excluded.state",(self.scope,state))
            return result

    def submit(self,*a,**kw):return self._apply(lambda q:q.submit(*a,**kw))
    def by_request(self,*a):return self._apply(lambda q:q.by_request(*a))


class ProtectedJobs(_QueueOperations):
    """Journal opaque job state in the diagnostic store's single-writer transaction.

    Execution targets exist only in this service process. A backup or restart
    can recover receipts but cannot dispatch a previous service instance's work.
    """
    def __init__(self,store,scope,now,history_limit=500):
        if store.mode!="diagnostic":raise ValueError("protected jobs require diagnostic storage")
        self.store=store
        self.scope=scope
        self.lock=store.lock
        self.queue=Jobs(history_limit=history_limit)
        self.peers=(self,)
        self.receipts={}
        self.path=store.root/"core.db"
        with self.lock,store._db(self.path) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS protected_jobs(
                    scope TEXT NOT NULL,id TEXT NOT NULL,record TEXT NOT NULL,PRIMARY KEY(scope,id));
                CREATE TABLE IF NOT EXISTS protected_job_requests(
                    scope TEXT NOT NULL,request TEXT NOT NULL,job TEXT NOT NULL,receipt TEXT,
                    PRIMARY KEY(scope,request));
                CREATE INDEX IF NOT EXISTS protected_requests_by_job ON protected_job_requests(scope,job);
            """)
            db.execute("INSERT OR IGNORE INTO metadata VALUES('protected_job_key',?)",(secrets.token_hex(32),))
            self.key=bytes.fromhex(db.execute("SELECT value FROM metadata WHERE key='protected_job_key'").fetchone()[0])
            for ident,raw in db.execute("SELECT id,record FROM protected_jobs WHERE scope=? ORDER BY rowid",(scope,)):
                job=Job(**json.loads(raw))
                if ident!=job.job_id or job.target:raise ValueError("invalid protected job")
                self.queue.records[ident]=job
            for request,job,receipt in db.execute(
                "SELECT request,job,receipt FROM protected_job_requests WHERE scope=?",(scope,)):
                if job not in self.queue.records:raise ValueError("invalid protected request")
                self.queue.requests[request]=job
                if receipt:self.receipts[request]=json.loads(receipt)
        def recover(q):
            q.pending(now)
            for job in list(q.records.values()):
                if job.status=="running":
                    q.finish(job.job_id,"failed","interrupted_outcome_unknown",now)
                elif job.status not in TERMINAL:
                    q.finish(job.job_id,"skipped","restart_context_lost",now)
        self._apply(recover)

    def ref(self,kind,*parts):
        return hmac.new(self.key,json.dumps([kind,*parts],ensure_ascii=False).encode(),hashlib.sha256).hexdigest()

    def _request_key(self,request):
        if not isinstance(request,str) or not 1<=len(request)<=96:raise ValueError("invalid request ID")
        kind="manual" if request.startswith("manual-") else "auto"
        return kind+"-"+self.ref("queue-request",request)

    def _apply(self,fn,receipt=None):
        with self.lock:
            old=self.queue
            q=Jobs(limit=old.limit,history_limit=old.history_limit)
            q.records=old.records.copy()
            q.active=old.active.copy()
            q.requests=old.requests.copy()
            result=fn(q)
            if q.records==old.records and q.requests==old.requests and receipt is None:return result
            removed=old.records.keys()-q.records.keys()
            with self.store._db(self.path) as db:
                for ident in removed:
                    db.execute("DELETE FROM protected_job_requests WHERE scope=? AND job=?",(self.scope,ident))
                    db.execute("DELETE FROM protected_jobs WHERE scope=? AND id=?",(self.scope,ident))
                for ident,job in q.records.items():
                    if job!=old.records.get(ident):
                        data=asdict(replace(job,target=""))
                        if job.name!="show ap debug client-table":data["binding"]=None
                        db.execute("INSERT INTO protected_jobs VALUES(?,?,?) ON CONFLICT(scope,id) "
                                   "DO UPDATE SET record=excluded.record",(self.scope,ident,json.dumps(data,allow_nan=False)))
                for req in q.requests.keys()-old.requests.keys():
                    db.execute("INSERT INTO protected_job_requests VALUES(?,?,?,NULL)",(self.scope,req,q.requests[req]))
                if receipt is not None:
                    req,details=receipt
                    details=dict(details,job_id=result.job_id,deadline=result.deadline,joined=req!=result.request_id)
                    db.execute("UPDATE protected_job_requests SET receipt=? WHERE scope=? AND request=?",
                               (json.dumps(details,allow_nan=False),self.scope,req))
            self.queue=q
            if removed:self.receipts={k:v for k,v in self.receipts.items() if k in q.requests}
            if receipt is not None:self.receipts[req]=details
            return result

    def by_request(self,request):
        with self.lock:return self.queue.by_request(self._request_key(request))

    def get(self,job_id):
        with self.lock:return self.queue.get(job_id)

    def submit(self,request,name,target,now,ttl=300,binding=None,receipt=None,context=None):
        req=self._request_key(request)
        def admit(q):
            q.pending(now)
            if name=="show ap debug client-table" and req not in q.requests and (name,target) not in q.active:
                local=sum(k[0]==name for k in q.active)
                others=sum(j.name==name and (j.status=="running" or
                    j.status in ("queued","deferred") and j.deadline>now)
                    for peer in self.peers if peer is not self for j in peer.queue.records.values())
                if local>=5 or local+others>=20:raise RuntimeError("AP admission limit")
            return q.submit(req,name,target,now,ttl,binding=binding,context=context)
        return self._apply(admit,(req,receipt) if receipt is not None else None)

    def purge_station(self,now):
        def redact(q):
            q.pending(now)
            for ident,job in q.records.items():
                if job.target and job.status in TERMINAL and job.name!="show ap debug client-table":
                    q.records[ident]=replace(job,target="",binding=None)
        self._apply(redact)
