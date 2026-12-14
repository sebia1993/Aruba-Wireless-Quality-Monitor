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

    def test_active_share_uses_complete_independent_denominators_and_exact_threshold(self):
        script = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
        subprocess.run(["node", "-e", r"""
        const fs=require('node:fs'), vm=require('node:vm'), assert=require('node:assert/strict');
        const box={window:{},document:{body:{dataset:{host:'service'}}},
                   location:{hash:''},URLSearchParams};
        vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),box);
        const model=box.window.AwqmUnified.loadSummaryModel, ids=['x','y'];
        const load=(values,total,extra={})=>({data_source:'cluster_load', registration_scope:'complete',
          observed_at:123,active_total:total,...extra,
          rows:values.map((active,i)=>({controller:ids[i],active,active_share_percent:99}))});
        let m=model({load:{ap:load([7,3],10),client:load([6996,3004],10000)}},ids);
        assert.equal(m.apShares[0].percent,70);
        assert.equal(m.apShares[0].concentrated,true);
        assert.equal(m.clientShares[0].concentrated,false);
        assert.equal(m.clientShares[0].percent,69.96);
        m=model({load:{ap:load([0,0],0),client:load([0,9],9)}},ids);
        assert.equal(m.apShares,null);
        assert.equal(m.clientShares[0].percent,0);
        assert.equal(m.clientShares[1].concentrated,true);
        for (const bad of [load([7],10),load([7,2],10),load([-1,11],10),
          load([7,3],10,{is_filtered_slice:true}),load([7,3],10,{filter_scope:'single_controller'}),
          load([7,3],10,{registration_scope:'partial'})]) {
          assert.equal(model({load:{ap:bad}},ids).apShares,null);
        }
        const fallback={available:true,verified_active_total:10,coverage:2,expected_controllers:2,
          rows:load([8,2],10).rows.map(row=>({...row,observed_at:100}))};
        m=model({load:{ap:{fallback},client:{fallback}}},ids);
        assert.equal(m.ap.fallback,true);
        assert.equal(m.apShares[0].percent,80);
        assert.equal(m.clientShares,null);
        """, str(script)], check=True)
