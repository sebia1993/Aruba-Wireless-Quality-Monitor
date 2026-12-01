import json,unittest,tempfile,io,sys
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout
from dataclasses import replace
from awqm.client_info_airtime import parse,inspect
from awqm.airtime_contract import (Counter,measured,estimated_transmission,ESTIMATE_CHECKS,ESTIMATE_MODEL,
    inspect_counter_pair,COUNTER_CHECKS,COUNTER_MODEL)
from awqm.aos8 import ParseError
from awqm.probe import main

MAC="02:ab:00:00:01:01"
def fixture(values=(0,100),target=MAC,peer=6,interface="wifi0",vdev="aruba000",keys=(196614,131078)):
    prefix="wlan: [382:F:DP] "
    rows=["Client Info","-----------","Start time: synthetic fixture",
        f"client-mac {target} at {interface} {vdev}",
        f"cfg80211tool {interface} dp_peer_stats {target}",
        prefix+"HTT_PEER_DETAILS_TLV:",prefix+f"sw_peer_id = {peer}"]
    for k,v in zip(keys,values):
        rows.extend([prefix+"HTT_TX_TID_STATS_V1_TLV:",prefix+f"sw_peer_id__tid_num = {k}",
            prefix+f"tid_tx_airtime = {v}",prefix+"HTT_MSDU_FLOW_STATS_TLV:",prefix+f"sw_peer_id = {peer}"])
    rows.append(f"cfg80211tool {interface} fc_peer_stats {target}")
    return "\n".join(rows)

class ClientInfoTests(unittest.TestCase):
    def test_target_echo_and_optional_probe_target_match_both_driver_samples(self):
        echo = f"(fixture) [node] #show ap debug client-info client-mac {MAC}\n"
        wrong = "02:ab:00:00:01:ff"
        for raw in (echo.replace(MAC, wrong) + fixture(), echo + echo + fixture(),
                    echo.replace("client-info", "client-stats") + fixture(), fixture() + "\n% Not authorized"):
            with self.subTest(raw=raw[:65]), self.assertRaises(ParseError):
                parse(raw)
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp)/"a", Path(tmp)/"b"
            a.write_text(echo + fixture())
            b.write_text(fixture(target=wrong))
            args = ["probe", "client-info-airtime", str(a), "--client-mac", MAC, "--detail"]
            with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as output:
                main()
            self.assertIsNone(json.loads(output.getvalue())["airtime_percent"])
            self.assertNotIn(MAC, output.getvalue())
            with patch.object(sys, "argv", args + ["--compare-file", str(b)]), patch("sys.stderr", new_callable=io.StringIO) as err:
                with self.assertRaises(SystemExit) as rejected:
                    main()
                self.assertEqual(rejected.exception.code, 2)
                self.assertNotIn(MAC, err.getvalue())
                self.assertNotIn(wrong, err.getvalue())

    def test_only_aggregate_layout_and_changes(self):
        a=parse(fixture());b=parse(fixture((5,90)))
        d=inspect(a,b)
        self.assertEqual(d["status"],"field_changes_observed")
        self.assertEqual((d["increased_fields"],d["decreased_fields"],d["unchanged_fields"]),(1,1,0))
        self.assertFalse(d["coverage_verified"]);self.assertFalse(d["unit_verified"])
        self.assertIsNone(d["airtime_percent"])
        for raw in (MAC,"wifi0","aruba000","196614","131078"):
            self.assertNotIn(raw,json.dumps(d))
        self.assertEqual(inspect(a,parse(fixture(peer=8)))["status"],"context_or_layout_changed")
        self.assertEqual(inspect(a,parse(fixture(keys=(196614,999))))["status"],"context_or_layout_changed")
        self.assertIsNone(inspect(a,parse(fixture(target="02:00:00:00:00:99")))["increased_fields"])
    def test_ambiguous_or_incomplete_subset_fails(self):
        for text in (fixture(keys=(1,1)),fixture().replace("tid_tx_airtime = 100","tid_tx_airtime = -1"),
            fixture().replace("tid_tx_airtime = 100","tid_tx_airtime = 18446744073709551616"),
            fixture().replace("tid_tx_airtime = 100","unrelated_field = 100"),
            fixture().replace("dp_peer_stats "+MAC,"dp_peer_stats 02:00:00:00:00:09"),
            fixture()+"\n--More--",fixture().replace("sw_peer_id = 6","sw_peer_id = x",1)):
            with self.subTest(text=text[-100:]):
                with self.assertRaises(ParseError):parse(text)
    def test_cli_pair_summary_has_no_raw_fields(self):
        with tempfile.TemporaryDirectory() as d:
            a=Path(d)/"a.txt";b=Path(d)/"b.txt"
            a.write_text(fixture());b.write_text(fixture((5,100)))
            output=io.StringIO()
            with patch.object(sys,"argv",["probe","client-info-airtime",str(a),"--compare-file",str(b),"--detail"]),redirect_stdout(output):
                main()
            r=json.loads(output.getvalue())
            self.assertEqual(r["increased_fields"],1)
            self.assertIsNone(r["airtime_percent"]);self.assertNotIn(MAC,output.getvalue())
    def test_measured_contract_rejects_invalid_values_and_flags(self):
        a=Counter(1000,1000,"us","tx","epoch","metric",True)
        b=replace(a,at=1060,value=30001000)
        self.assertEqual(measured(a,b).value,50)
        for bad in (replace(b,validated=1),replace(b,value=2**64),replace(b,metric_id=""),replace(b,value=True)):
            self.assertIsNone(measured(a,bad))


def estimate_fixture(**changes):
    data = dict(version=1,start=1000,end=1060,previous_epoch="private-epoch",
                current_epoch="private-epoch",scope="tx",byte_delta=9000000,
                groups=[dict(bytes=3000000,rate_mbps=24),dict(bytes=6000000,rate_mbps=48)],
                overhead_us=1000000,model=ESTIMATE_MODEL,
                checks={key:True for key in ESTIMATE_CHECKS})
    data.update(changes)
    return data


class EstimatedTransmissionTests(unittest.TestCase):
    def test_rate_distribution_and_overhead_are_explicit_and_not_measured(self):
        result=estimated_transmission(json.dumps(estimate_fixture()))
        self.assertEqual(result["payload_seconds"],2)
        self.assertEqual(result["overhead_seconds"],1)
        self.assertEqual(result["estimated_transmission_seconds"],3)
        self.assertEqual(result["estimated_transmission_percent"],5)
        self.assertEqual(result["method"],"estimated")
        self.assertEqual(result["scope"],"tx")
        self.assertEqual(result["model"],ESTIMATE_MODEL)
        self.assertIsNone(result["airtime_percent"])
        self.assertFalse(result["field_validated"])
        self.assertFalse(result["physical_occupancy_verified"])
        self.assertFalse(result["live_scoring_enabled"])
        self.assertNotIn("private-epoch",json.dumps(result))
        self.assertEqual(estimated_transmission(json.dumps(estimate_fixture(
            scope="whole_interval",overhead_us=58000000)))["estimated_transmission_percent"],100)

    def test_rejects_incomplete_distribution_unattested_inputs_and_overrun(self):
        checks={key:True for key in ESTIMATE_CHECKS}
        for changes in (
            dict(checks={**checks,"overhead_model":False}),
            dict(checks={**checks,"rate_distribution":1}),
            dict(checks={key:True for key in ESTIMATE_CHECKS if key!="scope_and_nonoverlap"}),
            dict(byte_delta=9000001),dict(byte_delta=True),dict(byte_delta=0),
            dict(current_epoch="other"),dict(previous_epoch=" ",current_epoch=" "),
            dict(start=True),dict(end=1181),dict(end=1000),
            dict(scope="unknown"),dict(version=True),dict(model="last-phy"),
            dict(overhead_us=58000001),dict(overhead_us=-1),
            dict(groups=[dict(bytes=9000000,rate_mbps=0)]),
            dict(groups=[dict(bytes=9000000,rate_mbps=float("nan"))]),
            dict(groups=[dict(bytes=9000000,rate_mbps=float("inf"))]),
            dict(groups=[dict(bytes=9000000,rate_mbps=10**500)]),
            dict(groups=[dict(bytes=3000000,rate_mbps=24),dict(bytes=6000000,rate_mbps=24)]),
            dict(groups=[dict(bytes=9000000,rate_mbps=24,last_rate=24)]),
            dict(groups=[dict(bytes=1,rate_mbps=i+1) for i in range(257)]),
        ):
            with self.subTest(changes=changes),self.assertRaises(ParseError):
                estimated_transmission(json.dumps(estimate_fixture(**changes)))
        for raw in ('{"version":1,"version":1}',"[", "["*1000, " "*64001):
            with self.subTest(raw=raw[:20]),self.assertRaises(ParseError):
                estimated_transmission(raw)

    def test_offline_cli_summary_and_failure_are_private(self):
        with tempfile.TemporaryDirectory() as d:
            file=Path(d)/"estimate.json"
            file.write_text(json.dumps(estimate_fixture()),encoding="utf-8")
            output=io.StringIO()
            with patch.object(sys,"argv",["probe","airtime-estimate",str(file),"--detail"]),redirect_stdout(output):
                main()
            result=json.loads(output.getvalue())
            self.assertEqual(result["kind"],"airtime-estimate")
            self.assertEqual(result["estimated_transmission_percent"],5)
            self.assertNotIn("private-epoch",output.getvalue())
            self.assertNotIn("9000000",output.getvalue())
            file.write_text(json.dumps(estimate_fixture(model="private-marker")),encoding="utf-8")
            with patch.object(sys,"argv",["probe","airtime-estimate",str(file)]),patch("sys.stderr",new_callable=io.StringIO) as err:
                with self.assertRaises(SystemExit) as failure:
                    main()
            self.assertEqual(failure.exception.code,2)
            self.assertNotIn("private-marker",err.getvalue())


def counter_fixture(**changes):
    previous=dict(at=1000,value=1000,unit="us",scope="tx",
                  epoch="private-epoch-marker",metric_id="private-metric-marker")
    data=dict(version=1,model=COUNTER_MODEL,previous=previous,
              current=dict(previous,at=1060,value=30001000),
              checks={key:True for key in COUNTER_CHECKS})
    data.update(changes)
    return data


class OfflineCounterPairTests(unittest.TestCase):
    def test_all_units_and_scopes_have_only_conditional_ratios(self):
        for unit,scale in (("us",1000000),("ms",1000),("ns",1000000000)):
            for scope in ("tx","rx","whole_interval"):
                with self.subTest(unit=unit,scope=scope):
                    data=counter_fixture()
                    data["previous"].update(unit=unit,scope=scope)
                    data["current"].update(unit=unit,scope=scope,value=1000+30*scale)
                    r=inspect_counter_pair(json.dumps(data))
                    self.assertEqual(r["conditional_counter_percent"],50)
                    self.assertEqual(r["scope"],scope)
                    self.assertEqual(r["unit"],unit)
                    self.assertEqual(r["duration_seconds"],60)
                    self.assertEqual(r["method"],"measured_counter_candidate")
                    self.assertIsNone(r["airtime_percent"])
                    self.assertFalse(r["field_validated"])
                    self.assertFalse(r["physical_occupancy_verified"])
                    self.assertFalse(r["live_scoring_enabled"])
                    self.assertNotIn("private-",json.dumps(r))
        data=counter_fixture()
        for change,expected in ((0,0),(60000000,100)):
            data["current"]["value"]=1000+change
            self.assertEqual(inspect_counter_pair(json.dumps(data))["conditional_counter_percent"],expected)

    def test_rejects_counter_context_and_invalid_samples(self):
        for change in (
            dict(unit="ms"),dict(scope="rx"),dict(epoch="different"),
            dict(metric_id="different"),dict(at=1000),dict(at=1181),
            dict(at=True),dict(at=-1),dict(value=999),dict(value=60001001),
            dict(value=True),dict(value=-1),dict(value=2**64),
            dict(value=1.0),dict(epoch=" "),dict(metric_id="x\n"),
            dict(unit=["us"]),dict(extra="x"),
        ):
            data=counter_fixture()
            data["current"].update(change)
            with self.subTest(change=change),self.assertRaises(ParseError):
                inspect_counter_pair(json.dumps(data))
        for key in COUNTER_CHECKS:
            for invalid in (False,1,None):
                data=counter_fixture()
                data["checks"][key]=invalid
                with self.subTest(key=key,invalid=invalid),self.assertRaises(ParseError):
                    inspect_counter_pair(json.dumps(data))
            data=counter_fixture()
            del data["checks"][key]
            with self.assertRaises(ParseError):
                inspect_counter_pair(json.dumps(data))
        for raw in ('{"version":1,"version":1}', "[", "["*1000, " "*64001,
                    json.dumps(counter_fixture(version=True)),
                    json.dumps(counter_fixture(model="private-model")),
                    json.dumps(counter_fixture(previous=None))):
            with self.assertRaises(ParseError):
                inspect_counter_pair(raw)

    def test_probe_keeps_counter_values_and_input_path_private(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"private-path-marker.json"
            path.write_text(json.dumps(counter_fixture()),encoding="utf-8")
            output=io.StringIO()
            with patch.object(sys,"argv",["probe","airtime-counter",str(path),"--detail"]),redirect_stdout(output):
                main()
            r=json.loads(output.getvalue())
            self.assertEqual(r["kind"],"airtime-counter")
            self.assertEqual(r["conditional_counter_percent"],50)
            self.assertIsNone(r["airtime_percent"])
            for marker in ("private-","30001000"):
                self.assertNotIn(marker,output.getvalue())
            path.write_text(json.dumps(counter_fixture(model="private-model")),encoding="utf-8")
            for kind in ("airtime-counter","airtime-estimate"):
                for missing in (False,True):
                    target=path.with_name("private-missing-marker.json") if missing else path
                    with patch.object(sys,"argv",["probe",kind,str(target)]),patch("sys.stderr",new_callable=io.StringIO) as err:
                        with self.assertRaises(SystemExit) as failure:
                            main()
                    self.assertEqual(failure.exception.code,2)
                    self.assertNotIn("private-",err.getvalue())


class PhysicalAirtimeIntegrationTests(unittest.TestCase):
    @staticmethod
    def fixture(estimate=False):
        from awqm.counter_epoch import CHECKS, MODEL
        from awqm.airtime_contract import PHYSICAL_COUNTER_MODEL, PHYSICAL_ESTIMATE_MODEL
        row = dict(generator_kind="ap", generator_id="private-generator",
                   target_id="private-target", session_id="private-session",
                   configuration_id="private-config", source_id="private-source",
                   generation_id="private-generation", metric_id="private-metric",
                   unit="bytes" if estimate else "us", scope="tx",
                   counter_width_bits=64, uac_id="private-uac", at=1000, value=1000)
        pair = dict(version=1, model=MODEL, previous=row,
                    current=dict(row, at=1060, value=9001000 if estimate else 30001000),
                    checks=dict.fromkeys(CHECKS, True))
        data = dict(version=2, model=PHYSICAL_ESTIMATE_MODEL if estimate else PHYSICAL_COUNTER_MODEL,
                    counter_pair=pair, checks=dict.fromkeys(ESTIMATE_CHECKS if estimate else COUNTER_CHECKS, True))
        if estimate:
            data.update(groups=[dict(bytes=3000000, rate_mbps=24),
                                dict(bytes=6000000, rate_mbps=48)], overhead_us=1000000)
        return data

    def test_physical_pair_to_both_numeric_contracts(self):
        for estimate, fn, field, expected in (
                (False, inspect_counter_pair, "conditional_counter_percent", 50),
                (True, estimated_transmission, "estimated_transmission_percent", 5)):
            data = self.fixture(estimate)
            data["counter_pair"]["current"]["uac_id"] = "private-changed-uac"
            result = fn(json.dumps(data))
            self.assertEqual(result[field], expected)
            self.assertEqual(result["model"], data["model"])
            self.assertEqual(result["counter_epoch_model"], data["counter_pair"]["model"])
            self.assertTrue(result["uac_changed"])
            for flag in ("physical_epoch_verified", "field_validated", "physical_occupancy_verified", "live_scoring_enabled"):
                self.assertFalse(result[flag])
            self.assertIsNone(result["airtime_percent"])
            self.assertNotIn("private-", json.dumps(result))

    def test_physical_boundaries_withhold_both_methods(self):
        for estimate, fn in ((False, inspect_counter_pair), (True, estimated_transmission)):
            for key, value in (("generation_id", "other"), ("session_id", "other"),
                               ("source_id", "other"), ("target_id", "other"),
                               ("configuration_id", "other"), ("metric_id", "other"),
                               ("scope", "rx"), ("value", 999), ("at", 1000)):
                with self.subTest(estimate=estimate, key=key):
                    data = self.fixture(estimate)
                    data["counter_pair"]["current"][key] = value
                    with self.assertRaises(ParseError):
                        fn(json.dumps(data))
            data = self.fixture(estimate)
            for row in ("previous", "current"):
                data["counter_pair"][row]["generator_kind"] = "wlc"
            data["counter_pair"]["current"]["uac_id"] = "other"
            with self.assertRaises(ParseError):
                fn(json.dumps(data))

    def test_wrong_units_false_checks_and_unbound_inputs(self):
        for estimate, fn in ((False, inspect_counter_pair), (True, estimated_transmission)):
            for change in ("unit", "physical_check", "numeric_check", "extra_delta", "version"):
                data = self.fixture(estimate)
                if change == "unit":
                    for row in ("previous", "current"):
                        data["counter_pair"][row]["unit"] = "frames"
                elif change == "physical_check":
                    data["counter_pair"]["checks"]["source_identity"] = False
                elif change == "numeric_check":
                    data["checks"][next(iter(data["checks"]))] = 1
                elif change == "extra_delta":
                    data["byte_delta"] = 9000000
                else:
                    data["version"] = True
                with self.subTest(estimate=estimate, change=change), self.assertRaises(ParseError):
                    fn(json.dumps(data))
        data = self.fixture(True)
        data["counter_pair"]["current"]["value"] += 1
        with self.assertRaises(ParseError):
            estimated_transmission(json.dumps(data))
        data = self.fixture()
        data["counter_pair"]["current"]["value"] = 60001001
        with self.assertRaises(ParseError):
            inspect_counter_pair(json.dumps(data))

    def test_actual_probe_paths_preserve_privacy(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private-manifest.json"
            for estimate, kind, field, expected in (
                    (False, "airtime-counter", "conditional_counter_percent", 50),
                    (True, "airtime-estimate", "estimated_transmission_percent", 5)):
                data = self.fixture(estimate)
                path.write_text(json.dumps(data), encoding="utf-8")
                output = io.StringIO()
                with patch.object(sys, "argv", ["probe", kind, str(path), "--detail"]), redirect_stdout(output):
                    main()
                result = json.loads(output.getvalue())
                self.assertEqual(result["kind"], kind)
                self.assertEqual(result[field], expected)
                self.assertNotIn("private-", output.getvalue())
                data["counter_pair"]["current"]["source_id"] = "private-other"
                path.write_text(json.dumps(data), encoding="utf-8")
                with patch.object(sys, "argv", ["probe", kind, str(path), "--detail"]), patch("sys.stderr", new_callable=io.StringIO) as err:
                    with self.assertRaises(SystemExit) as failure:
                        main()
                    self.assertEqual(failure.exception.code, 2)
                    self.assertNotIn("private-", err.getvalue())
