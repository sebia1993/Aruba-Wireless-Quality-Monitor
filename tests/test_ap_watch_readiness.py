from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

from awqm.ap_stability_api import route
from awqm.ap_stability_runtime import StabilityRuntime
from awqm.storage import Store
from awqm.worker import ControllerWorker
from test_ap_stability_runtime import feed, scope


class APWatchReadinessTests(TestCase):
    def test_registered_is_not_approved_or_verified_and_only_committed_fresh_cohorts_count(self):
        t=1800000000
        with ExitStack() as stack:
            root=Path(stack.enter_context(TemporaryDirectory()))
            store=stack.enter_context(Store(root))
            stack.enter_context(patch("awqm.ap_stability_runtime.confirmed_md_strict",
                                      side_effect=lambda s:(s,"strict-synthetic") if s else None))
            regs={"a":"a","b":"b","c":"c"}
            workers={key:ControllerWorker(key,None,wall=lambda:t) for key in regs}
            for key in ("a","b"):
                workers[key].session=key
            policy=store.stability
            configure={"now":t-2,"actor":"synthetic","reason":"test only"}
            ledger=StabilityRuntime(store)

            def read(now=t, uri="view=watch_readiness", hosts=regs, available=workers):
                return route(policy,urlsplit("/api/ap-availability?"+uri),None,admin=False,actor="operator",now=now,
                             audit=lambda *_:None,controllers=tuple(hosts),watch_registry=hosts,
                             watch_workers=lambda:available)

            disabled=read()[1]
            self.assertEqual(disabled,{"state":"disabled","registered":3,"approved":0,
                                       "verified":None,"observed":None,"shadow":True})
            conf=policy.configure({"enabled":True},version=0,**configure)
            self.assertEqual(read()[1]["state"],"approval_required")
            policy.configure({"scopes":[scope("synthetic","ab")]},version=conf["version"],**configure)
            self.assertEqual(read()[1]["approved"],2)
            self.assertEqual(read()[1]["observed"],0)
            for key in ("a","b"):
                feed(workers[key],t,owner="a")
            self.assertEqual(read()[1]["verified"],2)
            self.assertEqual(read()[1]["observed"],0)  # in-memory attempts are not committed coverage
            ledger.tick(workers,t)
            self.assertEqual(read()[1],{"state":"observed","registered":3,"approved":2,
                                        "verified":2,"observed":2,"shadow":True})
            self.assertEqual(read(now=t+661)[1]["observed"],0)
            # The stored slot approval remains visible, but changed host cannot use old verified evidence.
            changed=read(hosts={"a":"replacement","b":"b","c":"c"})[1]
            self.assertEqual((changed["approved"],changed["verified"],changed["observed"]),(2,1,0))
            self.assertIsNone(read(available=None)[1]["observed"])
            self.assertEqual(read(uri="view=watch_readiness&format=csv")[0],400)
            self.assertEqual(set(read()[1]),{"state","registered","approved","verified","observed","shadow"})
            # Same approved slot cannot present a pre-enable sample as newly observed.
            with policy.read() as tx:
                rev=tx.settings()["version"]
            policy.configure({"enabled":False},version=rev,now=t+10,actor="synthetic",reason="test only")
            policy.configure({"enabled":True},version=rev+1,now=t+11,actor="synthetic",reason="test only")
            with policy.read() as tx:
                before = tx.settings()
            self.assertEqual((read(now=t+11)[1]["verified"],read(now=t+11)[1]["observed"]),(0,0))
            with policy.read() as tx:
                self.assertEqual(tx.settings(),before)
            self.assertEqual(set(read()[1]),{"state","registered","approved","verified","observed","shadow"})
