"""Exercise the operator overview summary with deterministic fixtures."""
from pathlib import Path
import shutil
import subprocess
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "awqm/static/unified.js"
HARNESS = r"""
const fs = require("fs"), vm = require("vm"), assert = require("node:assert/strict");
const ctx = {window:{}, document:{body:{dataset:{}}}, location:{hash:""}, URLSearchParams};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const summarize = ctx.window.AwqmUnified.operatorOverview;
const row = {id:"radio-a", status:"danger", controller:"wlc-a"};
const data = {available:true, coherent_controllers:4, expected_controllers:4, published_at:100,
  rf_candidates:{candidate_total:0, coverage_status:"full", scope_rows:3, items:[]}};
assert.equal(summarize(data).state, "clear");
const quiet=ctx.window.AwqmUnified.operatorQuietSummary;
const known={...data,operator_quiet:{verified_at:93,recoveries:0}};
assert.match(quiet(known,false,false,100),/관측된 위험 없음/);
assert.match(quiet({...known,operator_quiet:{verified_at:93,recoveries:2}},false,false,100),/복귀 2건/);
assert.equal(quiet(known,true,false,100),null);
assert.equal(quiet(known,false,true,100),null);
assert.equal(quiet(known,false,false,121),null);
assert.equal(quiet({...known,coherent_controllers:3},false,false,100),null);
assert.equal(summarize({...data, paused:true}).state, "unknown");
assert.equal(summarize({...data, available:false}).state, "unknown");
assert.equal(summarize({...data, published_at:null}).state, "unknown");
assert.equal(summarize({...data, coherent_controllers:3}).state, "partial");
assert.equal(summarize(data, true).state, "partial");
assert.equal(summarize({...data, rf_candidates:{...data.rf_candidates, scope_rows:0}}).state, "partial");
assert.equal(summarize({...data, rf_candidates:{...data.rf_candidates, coverage_status:"partial"}}).state, "partial");
const warning = summarize({...data, coherent_controllers:3, rf_candidates:{candidate_total:14,
  coverage_status:"partial", danger_count:14, watch_count:0,
  items:[...Array(14)].map((_,i)=>({...row,id:"r"+i}))}});
assert.equal(warning.state, "candidates");
assert.equal(warning.items.length, 10);
assert.equal(warning.items[0].controller, "wlc-a");
assert.equal(warning.danger, 14);
assert.equal(warning.watch, 0);
assert.equal(summarize({...data, available:false, rf_candidates:{candidate_total:1,items:[row]}}).items.length, 0);
assert.equal(summarize({...data,rf_candidates:{...data.rf_candidates,maintenance_excluded:1}}).state,"partial");
const tab=ctx.window.AwqmUnified.operatorTabState;
assert.equal(tab(data,{},100).tone,"good");
assert.match(tab({...data,rf_candidates:{...data.rf_candidates,candidate_total:3,danger_count:2,watch_count:1}}, {},100).title,/2.*위험 참고/);
assert.match(tab({...data,rf_candidates:{...data.rf_candidates,candidate_total:3,danger_count:0,watch_count:3}}, {},100).title,/3.*주의 참고/);
assert.equal(tab(data,{},121).tone,"unknown");
assert.match(tab(data,{issues:[{reconnecting:false}]},100).title,/수집 연결 끊김/);
assert.equal(tab({...data,rf_candidates:{...data.rf_candidates,maintenance_excluded:1}}, {},100).tone,"unknown");
const deadline=ctx.window.AwqmUnified.maintenanceDeadline, active=ctx.window.AwqmUnified.activeMaintenance;
const now=Date.parse("2026-12-10T14:30:00Z"), id="a".repeat(32);
assert.equal(deadline("hour",now),now+3600000);
assert.equal(deadline("today",now),Date.parse("2026-12-10T15:00:00Z"));
assert.equal(deadline("off",now),null);
assert.equal(active([[id,now+1],["bad",now+10]],now).size,1);
assert.equal(active([[id,now]],now).size,0);
assert.equal(active([[id,now+86400001]],now).size,0);
const tone = ctx.window.AwqmUnified.radioMetricTone;
assert.equal(tone(49,"utilization",true), "good");
assert.equal(tone(50,"utilization",true), "warn");
assert.equal(tone(75,"utilization",true), "bad");
assert.equal(tone(10,"interference",true), "warn");
assert.equal(tone(30,"interference",true), "bad");
assert.equal(tone(0,"interference",false), "");
assert.equal(tone(null,"interference",true), "");
assert.equal(tone(101,"interference",true), "");
const age=ctx.window.AwqmUnified.observationTimeState;
assert.equal(age(100,true,100).text,"방금");
assert.equal(age(100,true,140).text,"40초 전");
assert.equal(age(100,true,160).tone,"warn");
assert.equal(age(100,true,280).tone,"prior");
assert.equal(age(100,true,3700).text,"1시간 전");
assert.equal(age(100,true,86500).text,"1일 전");
assert.equal(age(100,false,105).tone,"prior");
for(const notKnown of [false,"100",null,0,NaN,101])assert.equal(age(notKnown,true,100).tone,"unknown");
const crowd=ctx.window.AwqmUnified.radioClientCrowding;
const currentBoard={available:true,paused:false,published_at:100};
const currentRadio={display_fresh:true,observation_status:"observed",observed_at:95};
for(const [clients,tone] of [[0,null],[39,null],[40,"warn"],[59,"warn"],[60,"bad"],[100,"bad"],
                            [null,null],[NaN,null],[-1,null],[60.1,null],["60",null]]){
  assert.equal(crowd({...currentRadio,clients},currentBoard,false,101)?.tone??null,tone);
}
assert.equal(crowd({...currentRadio,clients:60},currentBoard,true,101),null);
for(const radio of [
  {...currentRadio,display_fresh:false},{...currentRadio,observation_status:"delayed"},
  {...currentRadio,observed_at:null},{...currentRadio,observed_at:101},{...currentRadio,retained_radio:{}}
])assert.equal(crowd({...radio,clients:60},currentBoard,false,101),null);
for(const board of [{...currentBoard,paused:true},{...currentBoard,available:false},{...currentBoard,published_at:105}])
  assert.equal(crowd({...currentRadio,clients:60},board,false,101),null);
assert.equal(crowd({...currentRadio,clients:60},currentBoard,false,121),null);
assert.match(crowd({...currentRadio,clients:60},currentBoard,false,101).text,/과밀/);
const headroom=ctx.window.AwqmUnified.apClientHeadroom;
for(const clients of [0,24,39])assert.equal(headroom({clients,observed_at:95},currentBoard,false,101),null);
for(const clients of [40,59,60,65]){
  const alert=headroom({clients,observed_at:95},currentBoard,false,101);
  assert.equal(alert.text,clients<60?"주의 참고":"과밀 참고");
  assert.equal(alert.tone,clients<60?"warn":"bad");
  assert.equal(alert.expires,120);
}
for(const v of [null,-1,40.3,"40",NaN])assert.equal(headroom({clients:v,observed_at:95},currentBoard,false,101),null);
assert.equal(headroom({clients:65,observed_at:95},currentBoard,false,121),null);
assert.equal(headroom({clients:65,observed_at:95},currentBoard,true,101),null);
assert.equal(headroom({clients:65,observed_at:105},currentBoard,false,101),null);
assert.equal(headroom({clients:65,observed_at:95},{...currentBoard,paused:true},false,101),null);
const collection = ctx.window.AwqmUnified.operatorCollectionStatus;
const device={id:"WLC-1",running:true,connection:"연결 성공",next_poll_at:132,observed_at:91};
const local={slots:[device],seenAt:98};
assert.equal(collection(null,local,true,100).caption,"최근 수집 · 다음 수집 32초");
assert.equal(collection(null,{...local,slots:[{...device,current_command:"fixture"}]},true,100).caption,"수집 중");
assert.equal(collection(null,{...local,seenAt:80},true,100).tone,"");
assert.equal(collection(null,{...local,slots:[{...device,observed_at:null}]},true,100).tone,"");
const lost={...device,connection:"연결 끊김"};
assert.equal(collection(null,{...local,slots:[lost]},true,100).issues[0].canRetry,true);
const backoff={...local,slots:[{...lost,retry_at:120}]};
assert.equal(collection(null,backoff,true,100).issues[0].canRetry,false);
const auth={...local,slots:[{...device,running:false,can_start:true,connection:"인증 실패"}]};
assert.equal(collection(null,auth,true,100).issues.length,0);
const incomplete={...local,slots:[{...lost,running:false,can_start:false}]};
assert.equal(collection(null,incomplete,true,100).issues[0].canRetry,false);
assert.equal(collection(null,{...local,handoff:true,slots:[lost]},true,100).issues.length,0);
const pair=[{...lost,last_transport_failure_at:90},{...lost,id:"WLC-2",last_transport_failure_at:96}];
const group=collection(null,{...local,slots:pair},true,100);
assert.match(group.caption,/모니터링 PC 네트워크 확인 필요/);
assert.equal(group.sharedTransport,true);
assert.equal(group.issues.length,0);
for(const slots of [
  [pair[0]], [pair[0],{...pair[1],last_transport_failure_at:59}],
  [pair[0],{...pair[1],running:false}], [pair[0],{...pair[1],connection:"인증 실패"}],
  [pair[0],{...pair[1],current_command:"CPU"}], [pair[0],{...pair[1],last_transport_failure_at:null}]
]) assert.notEqual(collection(null,{...local,slots},true,100).sharedTransport,true);
const service={available:true,published_at:90,controllers:[{id:"WLC-1",next_due_at:105,ssh_connection:{status:"disconnected"}}],
 radio_observation:{publication:{status:"ok",ttl_seconds:30,published_at:90}}};
assert.equal(collection(service,null,false,100).issues[0].canRetry,false);
assert.equal(collection(service,null,false,125).issues.length,0);
"""
class OperatorOverviewTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_summary_never_equates_partial_or_paused_with_normal(self):
        subprocess.run(["node", "-e", HARNESS, str(SOURCE)], check=True, timeout=15)


class WLCCardSummaryTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_timing_and_cause_fail_closed_without_fetch_or_rerender(self):
        script = r"""
const fs = require("fs"), vm = require("vm"), assert = require("node:assert/strict");
const ctx = {window:{}, document:{body:{dataset:{}}}, location:{hash:""}, URLSearchParams};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const {wlcCardSummary,wlcCountdownText,tickWlcCards}=ctx.window.AwqmUnified;
const live={available:true,paused:false};
const row={status:"조회 완료",ssh_connection:{status:"connected"},resource_collection:{cpu_status:"observed"},
  card_timing:{cpu_reply_ms:120,cpu_reply_valid_until:119,next_due_at:115}};
let summary=wlcCardSummary(row,live,100);
assert.equal(summary.reply,"CPU CLI 120 ms");
assert.equal(summary.hint,"");
assert.equal(wlcCountdownText(summary.due,100),"다음 수집 15초");
assert.equal(wlcCountdownText(summary.due,116),"다음 수집 시각 확인 중");
assert.equal(wlcCountdownText(null,100),"다음 수집 미확인");
assert.equal(wlcCardSummary(row,{...live,paused:true},100).due,null);
assert.equal(wlcCardSummary(row,{...live,available:false},100).reply,"CPU CLI 미확인");
assert.equal(wlcCardSummary(row,live,120).reply,"CPU CLI 미확인");
const protectedRow={...row,status:"CPU 보호 · 이용률 70% 이상",radio_observation_status:"protection_withheld"};
assert.match(wlcCardSummary(protectedRow,live,100).hint,/CPU 확인/);
const blocked={...row,ssh_connection:{status:"auth_blocked"},recent_error:"INTERNAL_SENTINEL"};
summary=wlcCardSummary(blocked,live,100);
assert.equal(summary.reply,"CPU CLI 미확인");
assert.equal(summary.due,null);
assert.match(summary.hint,/읽기 전용 계정/);
assert.doesNotMatch(summary.hint,/INTERNAL_SENTINEL/);
const controller={controller:"WLC-1",observation_status:"failed",reason:"transport_error",last_radio_success_at:81,
  last_radio_attempt_at:95,commands:{"show ap radio-summary":{status:"transport_error"}}};
const failed={...row,id:"WLC-1",radio_observation_status:"failed",ssh_connection:{status:"reconnecting"}};
const board={...live,published_at:96,radio_observation:{publication:{status:"ok"},controllers:{items:[controller]}}};
summary=wlcCardSummary(failed,board,100);
assert.equal(summary.priorRadioAt,81,"show the verified Radio measurement, not CPU time or publication");
assert.equal(summary.priorRadioUntil,216);
assert.match(summary.hint,/수집 PC 경로/,"retain the latest failure hint");
assert.equal(summary.reply,"CPU CLI 미확인");
for(const variant of [
  {...failed,matches_filter:false},{...failed,id:"different"}, {...failed,ssh_connection:{status:"auth_blocked"}},
  {...failed,ssh_connection:{status:"paused"}},{...failed,radio_observation_status:"protection_withheld"},
  {...failed,status:"CPU 보호 · 이용률 70% 이상"},
]) assert.equal(wlcCardSummary(variant,board,100).priorRadioAt,null);
for(const variant of [
  {...board,paused:true},{...board,available:false},{...board,published_at:101},
  {...board,radio_observation:{...board.radio_observation,publication:{status:"storage_failed"}}},
  ...[{...controller,last_radio_attempt_at:81},{...controller,last_radio_attempt_at:97},
     {...controller,last_radio_success_at:null},{...controller,reason:"auth_blocked"},
     {...controller,commands:{"show ap radio-summary":{status:"partial"}}}].map(item=>({
       ...board,radio_observation:{...board.radio_observation,controllers:{items:[item]}}
     })),
  {...board,radio_observation:{...board.radio_observation,controllers:{items:[controller,controller]}}},
]) assert.equal(wlcCardSummary(failed,variant,100).priorRadioAt,null);
assert.equal(wlcCardSummary(failed,board,217).priorRadioAt,null);
const visiblePrior={dataset:{wlcPriorUntil:"216"},remove(){this.removed=true;}};
tickWlcCards({querySelectorAll:selector=>selector==="[data-wlc-prior-until]"?[visiblePrior]:[]},216);
assert.equal(visiblePrior.removed,undefined);
tickWlcCards({querySelectorAll:selector=>selector==="[data-wlc-prior-until]"?[visiblePrior]:[]},217);
assert.equal(visiblePrior.removed,true);
const fake={dataset:{wlcDue:"115"},textContent:""};
const invalid={dataset:{wlcDue:"Infinity"},textContent:""};
tickWlcCards({querySelectorAll:()=>[fake,invalid]},107);
assert.equal(fake.textContent,"다음 수집 8초");
assert.equal(invalid.textContent,"다음 수집 미확인");
"""
        subprocess.run(["node", "-e", script, str(SOURCE)], check=True, timeout=15)


class ChannelDelayTests(unittest.TestCase):
    def test_channel_peak_uses_the_measurement_clock_and_scoped_owner(self):
        from tempfile import TemporaryDirectory
        from awqm.operations_overview import summarize
        from awqm.storage import Store
        from tools.ui3_radio_delay import AT, ChannelFixture

        with TemporaryDirectory() as tmp, Store(Path(tmp)/"data", mode="diagnostic") as store:
            fixture = ChannelFixture(store)

            def usage(**filters):
                board = summarize(fixture.view, filters, source="desktop")
                return {r["id"]: r.get("channel_usage") for r in board["controllers"]}

            fixture.publish(-1)
            self.assertEqual(usage()["WLC-1"], {"status":"unmeasured"})
            fixture.publish(0, value=82)
            self.assertEqual(usage()["WLC-1"]["status"], "current")
            fixture.publish(105)
            previous = usage()["WLC-1"]
            self.assertEqual(previous["status"], "delayed")
            self.assertEqual((previous["value"], previous["observed_at"]), (82, AT))
            self.assertNotIn("02:00:", repr(previous))
            self.assertIsNone(usage(controller="WLC-2")["WLC-1"])
            self.assertIsNone(usage(q="FIXTURE-AP-2")["WLC-1"])
            fixture.publish(126, value=None, second=94)
            self.assertEqual(usage()["WLC-1"], previous, "an incomplete Radio reply is not a recovery")
            fixture.publish(179, second=96)
            self.assertEqual(usage()["WLC-1"], previous)
            self.assertEqual(usage()["WLC-2"]["value"], 96)
            fixture.publish(180)
            self.assertEqual(usage()["WLC-1"], {"status":"expired"})
            fixture.publish(181, value=0)
            self.assertEqual(usage()["WLC-1"]["status"], "current")
            self.assertEqual(usage()["WLC-1"]["value"], 0)
            fixture.publish(185, command="transport_error")
            self.assertEqual(usage()["WLC-1"]["status"], "delayed")
            fixture.publish(186)
            self.assertEqual(usage()["WLC-1"]["status"], "delayed",
                             "another publication of the same sample must not resolve a failed poll")
            fixture.publish(187, command="permission_denied")
            self.assertIsNone(usage()["WLC-1"])


    def test_missing_field_cannot_cross_a_replaced_worker_or_a_changed_channel(self):
        from tempfile import TemporaryDirectory
        from awqm.operations_overview import summarize
        from awqm.storage import Store
        from tools.ui3_radio_delay import ChannelFixture

        for change in ("worker", "channel", "reset", "denied"):
            with self.subTest(change=change), TemporaryDirectory() as tmp, Store(Path(tmp)/"data", mode="diagnostic") as store:
                fixture = ChannelFixture(store)
                fixture.publish(0, value=82)
                if change == "worker":
                    fixture.first_worker = "replacement"
                elif change == "channel":
                    fixture.first_channel = 48
                elif change == "reset":
                    fixture.view.reset_operator_daily_peaks()
                    before = summarize(fixture.view, {}, source="desktop")
                    self.assertNotIn("channel_usage", before["controllers"][0])
                elif change == "denied":
                    fixture.publish(50, command="permission_denied")
                fixture.publish(60, value=None)
                board = summarize(fixture.view, {}, source="desktop")
                self.assertEqual(board["controllers"][0]["channel_usage"], {"status": "unmeasured"})
