import tempfile,unittest
from pathlib import Path
from threading import Event
from awqm.diagnostic import collect_controller,collect_readings,run_trial
from awqm.ssh_shell import ShellError,ShellSession
from awqm.storage import Store
from test_aos8 import sample
from test_client import table

class Clock:
    t=120
    def now(self):return self.t

class Session:
    def __init__(self,mode="normal"):
        inv,active,radio,assoc=sample()
        self.responses={"show cpuload":"user 10%, system 10%, idle 80%",
            "show ap radio-summary":radio,"show ap active details":active,
            "show ap database long":inv,"show ap association":assoc,
            "show ap bss-table":"% Invalid command"}
        if mode=="high":self.responses["show cpuload"]="user 50%, system 30%, idle 20%"
        self.mode=mode;self.closed=False;self.calls=[]
    def open(self):
        if self.mode=="auth":
            class AuthenticationException(Exception):pass
            raise AuthenticationException()
    def run(self,name,**kwargs):
        self.calls.append(name)
        return self.responses[name]
    def close(self):self.closed=True

class DiagnosticTests(unittest.TestCase):
    def test_transport_retry_only_for_a_lost_shell_or_network_deadline(self):
        from test_scheduler import Channel, Clock as ShellClock, Transport
        for chunks,retry in (([],True),([b""],True),([b"x"*100],False),([b"\xff"],False)):
            with self.subTest(chunks=chunks):
                clock=ShellClock()
                channel=Channel([b"device>"])
                session=ShellSession(Transport(channel),clock.now,clock.sleep,max_bytes=32)
                session.open()
                channel.chunks=chunks.copy()
                _,_,rows=collect_readings(session,clock=clock.now)
                self.assertEqual(rows[0]["status"],"transport_error")
                self.assertIs(rows[0]["retryable_disconnect"],retry)
                self.assertTrue(channel.closed)
        for exc,stop,retry in ((OSError("socket failure"),False,True),(EOFError(),False,True),
                               (ShellError("pager limit"),False,False),(ValueError("invalid command"),False,False),
                               (ConnectionResetError(),True,False)):
            with self.subTest(failure=type(exc),stop=stop):
                stopped=Event()
                class Failing:
                    def run(self,*args,**kwargs):
                        if stop:
                            stopped.set()
                        raise exc
                _,_,rows=collect_readings(Failing(),stopped=stopped)
                self.assertIs(rows[0]["retryable_disconnect"],retry)
    def test_command_start_and_private_parse_reasons(self):
        session=Session()
        session.responses["show ap radio-summary"]="unrecognized private raw text"
        session.responses["show ap database long"]=session.responses["show ap database long"].replace("Total APs:1","Total APs:2")
        session.responses["show ap association"]+="\n-- More --"
        started=[]
        def on_start(command):
            self.assertEqual(started,session.calls)
            started.append(command)
        results,_,rows=collect_readings(session,on_command_start=on_start)
        reasons={r["command"]:r.get("reason_code") for r in rows}
        self.assertEqual(started,session.calls)
        self.assertIn("show ap active details",results)
        self.assertEqual(reasons["show ap radio-summary"],"TABLE_TITLE_MISSING")
        self.assertEqual(reasons["show ap database long"],"TABLE_ROW_COUNT_MISMATCH")
        self.assertEqual(reasons["show ap association"],"PAGING_INCOMPLETE")
        self.assertNotIn("private",str(rows))
        deferred=[]
        collect_readings(session,budget=0,on_command_start=deferred.append)
        self.assertEqual(deferred,[])

    def test_limited_round_and_partial_failure(self):
        with tempfile.TemporaryDirectory() as root:
            store=Store(root,mode="diagnostic");clock=Clock()
            a,b=Session(),Session("high")
            result=run_trial([("W1","a"),("W2","b")],lambda h:a if h=="a" else b,store,clock.now,clock.now)
            self.assertEqual(result["coherent_controllers"],1)
            self.assertEqual(result["merged_radios"],2)
            self.assertEqual(result["written"],2)
            self.assertEqual(b.calls,["show cpuload"])
            self.assertTrue(a.closed and b.closed)
            self.assertEqual(store.snapshot()["mode"],"diagnostic")
            self.assertFalse(result["field_validated"])
            self.assertTrue(all(r["status"]=="UNKNOWN" and r["score"] is None for r in store.snapshot()["radios"]))
            self.assertEqual(store.snapshot()["events"],[])
            self.assertTrue(all(r["source"]=="aos8-cli-unvalidated" for r in store.snapshot()["radios"]))
    def test_authentication_stop(self):
        with tempfile.TemporaryDirectory() as root:
            store=Store(root,mode="diagnostic");clock=Clock()
            calls=[];s=Session("auth")
            def factory(host):
                calls.append(host);return s
            r=run_trial([("W1","a"),("W2","b")],factory,store,clock.now,clock.now)
            self.assertEqual(calls,["a"])
            self.assertEqual(r["status"],"authentication_rejected")
            self.assertEqual(r["connections"]["W2"],"authentication_attempts_stopped")
            self.assertTrue(s.closed)
    def test_budget_deferral(self):
        c=Clock();s=Session()
        r=collect_controller("W1",s,c.now,c.now,budget=0)
        self.assertIsNone(r.snapshot)
        self.assertEqual(s.calls,[])
        self.assertTrue(all(x["status"]=="budget_deferred" for x in r.commands))
    def test_no_synthetic_data_in_diagnostic(self):
        from tools.fixtures.demo import synthetic_rows
        with tempfile.TemporaryDirectory() as root:
            s=Store(root,mode="diagnostic")
            with self.assertRaises(ValueError):s.save(next(synthetic_rows(120)))
