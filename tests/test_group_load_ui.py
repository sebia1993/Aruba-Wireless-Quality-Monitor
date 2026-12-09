import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node required for the board projection")
class GroupLoadUITest(unittest.TestCase):
    def test_only_exact_group_participates_and_round_difference_is_explicit(self):
        script = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
        subprocess.run(["node", "-e", r"""
        const fs=require('node:fs'), vm=require('node:vm'), assert=require('node:assert/strict');
        const box={window:{},document:{body:{dataset:{host:'service'}}},
                    location:{hash:''},URLSearchParams};
        vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),box);
        const model=box.window.AwqmUnified.loadSummaryModel;
        const a=['w1','w2','w3','w4'], b=['w5','w6'];
        const group=(members,values,at,source='w1',membership=45)=>({
          registration_scope:'complete',observed_at:at,membership_at:membership,source,
          active_total:values.reduce((sum,x)=>sum+x,0),standby_total:0,
          rows:members.map((controller,i)=>({controller,active:values[i],standby:null}))
        });
        const load=(...groups)=>({data_source:'cluster_load',groups});
        const aa=group(a,[2,2,1,0],50), ab=group(b,[0,0],50,'w5');
        const ca=group(a,[1,2,4,1],57), cb=group(b,[5,0],54,'w5');
        const data={load:{ap:load(aa,ab),client:load(ca,cb)}};
        assert.match(model(data,a).apLeader,/공동 최다 w1, w2 2대 \(40%\)/);
        assert.match(model(data,a).clientLeader,/w3 4대 \(50%\)/);
        assert.match(model(data,b).apLeader,/0대 · 비율 없음/);
        assert.match(model(data,b).clientLeader,/w5 5대 \(100%\)/);
        assert.equal(model(data,[...a,...b]).ap,null);
        const delayed=model({load:{ap:load(aa),client:load({...ca,observed_at:95,membership_at:46})}},a);
        assert.equal(delayed.client.at,95);
        assert.equal(delayed.differentRounds,true);
        assert.equal(model(data,a).differentRounds,false);
        const mismatch={...aa,rows:aa.rows.slice(0,3)};
        const held={...load(mismatch),last_valid:{groups:[aa]}};
        assert.equal(model({load:{ap:held}},a).ap,null);
        assert.equal(model({load:{ap:held}},a).apLast,50);
        const fallback={available:true,verified_active_total:5,expected_controllers:4,coverage:4,
           rows:aa.rows.map(r=>({...r,observed_at:45}))};
        assert.equal(model({load:{ap:{fallback}}},a).ap.fallback,true);
        assert.equal(model({load:{ap:{fallback}}},b).ap,null);
        """, str(script)], check=True)
