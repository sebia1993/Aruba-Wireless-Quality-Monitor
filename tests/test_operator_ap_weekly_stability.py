"""Seven completed KST days; missing sampled planes cannot give a score."""
from datetime import datetime
import unittest

from awqm.operator_ap_weekly_stability import APStatusWeek, RFStabilityWeek, rank_weekly_stability

DAY=86400
MON=int(datetime.fromisoformat("2026-12-14T00:00:00+09:00").timestamp())
OWNER="192.0.2.1"
MAC="02:00:00:00:00:01"
PHYSICAL="lab:"+MAC
NAME="LAB-3F-01"
WLC="WLC-A"
GOOD=dict(mac=MAC,name=NAME,model="535",ip="192.0.2.51",switch_ip=OWNER,status="Up")


class StatusWeekTests(unittest.TestCase):
    def setUp(self):
        self.status=APStatusWeek()

    def push(self,offset,state,*,sample=None,model="535",name=NAME):
        self.status.observe([dict(GOOD,status=state,model=model,name=name)],
                            {MAC} if (state=="Up" if sample is None else sample) else set(),
                            OWNER,2*DAY+offset,MON+offset)

    def test_flap_only_on_real_consecutive_verified_transitions(self):
        first=-DAY+500
        for i,state in enumerate(("Up","Down","Up","Down","Up","Up")):
            self.push(first+i*120,state)
        self.push(10,"Up")
        result=self.status.snapshot({MAC:NAME},MON+11)
        self.assertEqual(result,{MAC:{MON-DAY:(True,True)}})

    def test_discontinuity_and_ambiguous_unproved_down_are_not_events(self):
        self.push(-DAY+10,"Down")
        self.push(-DAY+20,"Up")
        self.status.withdraw()
        self.push(-DAY+30,"Down")
        self.push(-DAY+40,"Up")
        self.push(-DAY+50,"Up")
        self.push(5,"Up")
        self.assertEqual(self.status.snapshot({MAC:NAME},MON+6),{MAC:{MON-DAY:(False,False)}})
        self.push(20,"Up",model="AP-505")
        self.assertEqual(self.status.snapshot({MAC:NAME},MON+21),{})

    def test_model_change_clock_jump_and_expired_frame_withhold(self):
        self.push(-DAY+10,"Up")
        self.push(-DAY+20,"Up")
        self.push(5,"Up",model="AP-635")
        self.assertEqual(self.status.snapshot({MAC:NAME},MON+6),{})
        self.assertEqual(self.status.snapshot({MAC:NAME},MON+670),{})
        self.status.observe([GOOD],{MAC},OWNER,2*DAY+10,MON+3000)
        self.status.observe([GOOD],{MAC},OWNER,2*DAY+20,MON+3010)
        self.assertEqual(self.status.snapshot({MAC:NAME},MON+3011),{})


class RFStabilityTests(unittest.TestCase):
    def test_scope_radio_membership_and_no_history_join(self):
        h=RFStabilityWeek()
        earlier=MON-DAY+500
        def frame(at,values,*,epoch=("instance",1),scope=("0","1")):
            h.observe(WLC,at,epoch,{PHYSICAL:(NAME,scope,values)})
        frame(earlier,(30,70))
        frame(earlier+120,(76,5))
        frame(earlier+240,(80,None))
        frame(MON+10,(10,20))
        self.assertEqual(h.days(WLC,PHYSICAL,NAME,MON+11),{MON-DAY:True})
        frame(MON+30,(20,30),epoch=("instance",2))
        self.assertEqual(h.days(WLC,PHYSICAL,NAME,MON+31),{})
        frame(MON+60,(30,),epoch=("instance",2),scope=("1",))
        self.assertEqual(h.days(WLC,PHYSICAL,NAME,MON+61),{})
        self.assertEqual(h.days("WLC-B",PHYSICAL,NAME,MON+61),{})


class RankingTests(unittest.TestCase):
    def test_four_common_day_components_withhold_missing_and_sort_top_ten(self):
        ds=[MON-i*DAY for i in range(1,8)]
        sources=[]
        for i in range(13):
            status={day:(i==1,i<2) for day in ds}
            client={day:(60 if i<2 else 20) for day in ds}
            rf={day:i<2 for day in ds}
            sources.append((f"AP-{i:02}",status,client,rf))
        sources.append(("unknown",{}, {day:99 for day in ds},{day:True for day in ds}))
        sources.append(("not-common",{d:(False,False) for d in ds[:3]},
                        {d:99 for d in ds[3:]},{d:True for d in ds}))
        out=rank_weekly_stability(MON+10,sources)
        self.assertEqual((out["considered"],out["scored"],len(out["rows"])),(15,13,10))
        self.assertEqual([r["name"] for r in out["rows"][:3]],["AP-01","AP-00","AP-02"])
        self.assertEqual([r["score"] for r in out["rows"][:3]],[0,25,100])
        self.assertEqual(out["rows"][0]["observed_days"],7)

    def test_today_excluded_and_fewer_than_three_joint_days_withheld(self):
        out=rank_weekly_stability(MON+500,[("LAB",{
            MON:(True,True),MON-DAY:(False,False),MON-2*DAY:(False,False)},
            {MON:99,MON-DAY:0,MON-2*DAY:0},{MON:True,MON-DAY:False,MON-2*DAY:False})])
        self.assertEqual(out["scored"],0)
        self.assertEqual(out["rows"],[])


class ProjectionTests(unittest.TestCase):
    def test_current_bound_physical_ap_fuses_all_four_sources_without_mac_in_result(self):
        from tempfile import TemporaryDirectory
        from urllib.parse import urlsplit
        from awqm.diagnostic_view import DiagnosticView
        from awqm.model import Radio
        from awqm.operations_queries import ap_stability_response
        from awqm.storage import Store

        now=MON+10
        with TemporaryDirectory() as tm,Store(tm,mode="diagnostic") as store:
            radio=Radio(PHYSICAL+":0",PHYSICAL,NAME,WLC,"5GHz",44,now,25,12,-90,
                        source="aos8-cli-unvalidated")
            store.save(radio)
            view=DiagnosticView(store,lambda:now,selected_controllers=(WLC,))
            view.publish({},[(radio.radio_id,now)])
            # Put these through the bounded RF capture, keeping current epoch
            # identical; this fixture doesn't pretend the synthetic is real WLC.
            samples={day:(True,False) for day in (MON-DAY,MON-2*DAY,MON-3*DAY)}
            clients={day:60 for day in samples}
            for at in sorted(samples):
                view.operator_stability_rf.observe(WLC,at+120,("rf",1),
                                                    {PHYSICAL:(NAME,(("r0","5GHz"),),(68,))})
            view.operator_stability_rf.observe(WLC,now,("rf",1),{PHYSICAL:(NAME,(("r0","5GHz"),),(70,))})
            # Actual scoring must see the same current verified publish frame.
            view._operator_rf_frames[WLC]=((now,("rf",1),60,{}),None)
            def read(slot,allowed):
                self.assertEqual((slot,allowed),(WLC,{MAC:NAME}))
                return {MAC:(samples,clients)}
            q=urlsplit("/api/observations/ap-weekly-stability?wlc="+WLC)
            def request(slots=(WLC,)):
                return ap_stability_response(q,view,slots=slots,lookup=read)
            status,result=request()
            self.assertEqual(status,200)
            self.assertEqual(result["stability"]["rows"][0]["score"],50)
            self.assertNotIn(MAC,str(result))
            self.assertEqual(request(("Other",))[0],404)
            view.pending_writes_blocked=True
            self.assertIsNone(request()[1]["stability"])


class CollectorStatusTests(unittest.TestCase):
    def test_collecting_private_rollups_from_verified_frames(self):
        from awqm.ap_client_surge import APClientSurgeHistory
        from test_ap_client_surge import APClientSurgeSourceTests
        f=APClientSurgeSourceTests()
        history=APClientSurgeHistory()
        scope=((NAME,"192.0.2.1",((1,"5GHz"),)),"AP-535")
        for offset in (-3*DAY,-2*DAY,-DAY,0):
            for adjustment in (600,700):
                stamp=5*DAY+offset+adjustment
                inv,active,_=f.fixtures(0,stamp+100)
                inv.rows[0].update(name=NAME,mac=MAC)
                active.rows[0]["name"]=NAME
                history.observe_weekly_status(inv,active,f.host,stamp+110,MON+offset+adjustment+110)
            history.record({MAC:(scope,60)},stamp+100,observed_at=MON+offset+adjustment+100)
        actual=history.weekly_stability_sources({MAC:NAME},MON+815)
        status,clients=actual[MAC]
        self.assertEqual(len(status),3)
        self.assertEqual(set(status.values()),{(False,False)})
        self.assertEqual(set(clients.values()),{60})
        history.reset()
        self.assertEqual(history.weekly_stability_sources({MAC:NAME},MON+816),{})
