"""Current AP threshold notification baselines; no live equipment."""
from pathlib import Path
import shutil
import subprocess
import unittest


class NotificationEvidence(unittest.TestCase):
    def test_full_physical_set_not_ranked_cards_and_rejects_partial(self):
        from awqm.operations_overview import operator_notification_snapshot
        from hashlib import sha256

        class View:
            ap_index = {**{f"r{i}": f"physical{i}" for i in range(7)}, "other": "physical0"}

            def token(self, value):
                return sha256(value.encode()).hexdigest()[:32]

        rows = [({"id": key, "controller": "syntheticWLC", "observed_at": 100, "freshness": "observed"}, None,
                 {"status": "danger", "complete_metrics": True}) for key in View.ap_index]
        states = {"syntheticWLC": {"strict_fresh": True, "observation_status": "observed",
                                   "connected": True, "last_radio_success_at": 100,
                                   "last_db_commit_at": 100, "sample_radio_interval": 15}}
        def evaluate(records=rows, controllers=("syntheticWLC",)):
            return operator_notification_snapshot(View(), records, controllers, states, now=105,
                                                  available=True, publication_status="ok")
        frame = evaluate()
        self.assertEqual(len(frame["danger"]), 7)
        self.assertEqual(set(frame), {"samples", "danger"})
        self.assertNotIn("physical", repr(frame))
        self.assertNotIn("syntheticWLC", repr(frame))
        self.assertIsNone(evaluate(controllers=("syntheticWLC","not-polled")))
        self.assertIsNone(evaluate(rows[:-1]+[(rows[-1][0], None, {"status": "danger"})]))
        self.assertIsNone(evaluate([]))
        self.assertIsNone(evaluate(rows[:-1]+[({**rows[-1][0], "freshness": "stale_or_unconfirmed"},
                                               None, rows[-1][2])]))
        states["syntheticWLC"]["unidentified_radios"] = 1
        self.assertIsNone(evaluate())
        states["syntheticWLC"]["unidentified_radios"] = 0
        states["syntheticWLC"]["observation_status"] = "delayed"
        self.assertIsNone(evaluate())


@unittest.skipUnless(shutil.which("node"), "Node is required")
class NotificationTransitions(unittest.TestCase):
    def test_baseline_new_only_cooldown_and_out_of_order(self):
        script = r"""
const assert=require("node:assert/strict");
global.window={}; global.document={body:{dataset:{}}}; global.location={hash:""};
require("./awqm/static/unified.js");
const tracker=window.AwqmUnified.operatorNotificationTracker();
const key=c=>c.repeat(32);
const frame=(time,ids)=>({samples:[[key("a"),time]],danger:ids.map(key)});
const read=(f,scope="all",now=1000)=>tracker.read(f,scope,now);
assert.deepEqual(read(frame(100,["b","c","d","e","f","1"])),[]);
assert.deepEqual(read(frame(100,["b","2"])),[]);
assert.deepEqual(read(frame(99,["b","2"])),[]);
assert.deepEqual(read(frame(101,["1","b","2"])),[key("2")]);
assert.deepEqual(read(frame(102,["b"])),[]);
assert.deepEqual(read(frame(103,["b","2"])),[]);
assert.deepEqual(read(frame(104,["b"])),[]);
assert.deepEqual(read(frame(105,["b","2"]),"all",302000),[key("2")]);
assert.deepEqual(read(frame(106,["3"]),"filtered"),[]);
assert.deepEqual(read(null,"filtered"),[]);
assert.deepEqual(read(frame(107,["4"]),"filtered"),[]);
const dual=(a,b,ids)=>({samples:[[key("a"),a],[key("c"),b]],danger:ids.map(key)});
assert.deepEqual(read(dual(100,100,["1"]),"dual"),[]);
assert.deepEqual(read(dual(101,99,["d"]),"dual"),[]);
assert.deepEqual(read(dual(101,100,["d"]),"dual"),[key("d")]);
tracker.reset();
assert.deepEqual(read(frame(108,["5"]),"filtered"),[]);
"""
        result = subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
