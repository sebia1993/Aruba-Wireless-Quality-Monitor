"""Verify the first live-storage projection against real isolated SQLite data."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from datetime import datetime

from awqm.model import Radio
from awqm.offline_analysis_package import PackageError, decode_package, encode_package
from awqm.offline_analysis_producer import build_radio_package, project_radio_package
from awqm.storage import Store


class OfflineAnalysisProducerTests(unittest.TestCase):
    def test_real_raw_scope_no_synthetic_state_secrets_or_missing_as_zero(self):
        base = 1797420000
        with TemporaryDirectory() as folder, Store(Path(folder),mode="diagnostic") as store:
            source=Radio("raw-radio","private-ap-02:aa:bb:cc:dd:ee","secret AP name",
                         "wlc-first","5GHz",44,base,0,2,-91,0,source="aos8-cli-unvalidated")
            stored=[source,replace(source,observed_at=base+1,clients=None),
                    replace(source,observed_at=base+2,controller="other-owner",utilization=99),
                    replace(source,observed_at=base+3,complete=False,utilization=98),
                    replace(source,observed_at=base+4,utilization=97),
                    replace(source,radio_id="not-selected",observed_at=base+1,utilization=96)]
            store.save_batch(stored)
            role={"raw-radio":"wlc-first"}
            package=build_radio_package(store,role,base,base+4,cutoff=base+10,password="fixture")
            doc=decode_package(package,password="fixture")
            rows=doc["sections"]["radio"]
            self.assertEqual([r["utilization"] for r in rows],[0,0])
            self.assertEqual(rows[0]["ap_id"],rows[1]["ap_id"])
            self.assertEqual(doc["sections"]["client_totals"][0]["count"],0)
            self.assertEqual(len(doc["sections"]["client_totals"]),1)
            self.assertEqual(doc["manifest"]["items"]["client_totals"]["status"],"partial_raw")
            self.assertEqual(doc["manifest"]["items"]["radio"]["status"],"partial_raw")
            self.assertEqual(doc["manifest"]["items"]["wlc"]["status"],"unavailable")
            self.assertEqual(set(doc["sections"]),{"radio","client_totals"})
            for private in ("02:aa:bb:cc:dd:ee","secret AP name","wlc-first","raw-radio","other-owner"):
                self.assertNotIn(private,str(doc))
            second=build_radio_package(store,role,base,base+4,cutoff=base+10,password="fixture")
            self.assertNotEqual(rows[0]["ap_id"],decode_package(second,password="fixture")["sections"]["radio"][0]["ap_id"])
            with self.assertRaises(ValueError):
                store.offline_raw_radio_rows(("raw-radio",),base,base+4,limit=1)
            with self.assertRaises(PackageError):
                build_radio_package(store,{"raw-radio":"unused"},base,base+4,cutoff=base+10,password="fixture")
            self.assertEqual(store.history("raw-radio",base,base+5)[0]["ap_name"],"secret AP name")

    def test_future_cutoff_is_exclusive_and_original_request_survives_encoding(self):
        base=1797422400
        with TemporaryDirectory() as folder, Store(Path(folder),mode="diagnostic") as store:
            source=Radio("raw-radio","physical-ap","AP","wlc-first","5GHz",44,base,
                         0,2,-91,0,source="aos8-cli-unvalidated")
            store.save_batch([source,replace(source,observed_at=base+1,clients=None),
                              replace(source,observed_at=base+2,clients=98),
                              replace(source,observed_at=base+3,clients=99)])
            args=(store,{"raw-radio":"wlc-first"},base)
            manifest,sections=project_radio_package(*args,base+2,cutoff=base+2,requested_end=base+5)
            parsed=decode_package(encode_package(manifest,sections,password="fixture"),password="fixture")
            self.assertEqual(len(parsed["sections"]["radio"]),2)
            self.assertEqual([row["count"] for row in parsed["sections"]["client_totals"]],[0])
            for field,seconds in (("requested_end",base+5),("cutoff",base+2),("actual_end",base+1)):
                self.assertEqual(int(datetime.fromisoformat(parsed["manifest"][field]).timestamp()),seconds)
            with self.assertRaises(PackageError):
                project_radio_package(*args,base+3,cutoff=base+2,requested_end=base+5)

    def test_hourly_utilization_from_committed_bound_raw_only(self):
        base = 1797422400
        self.assertEqual(base % 3600,0)
        with TemporaryDirectory() as folder, Store(Path(folder),mode="diagnostic") as store:
            raw=Radio("r","physical","private","owner","5GHz",44,base+1,
                      0,2,-90,0,source="aos8-cli-unvalidated",epoch="validated")
            store.save_batch([raw,
                replace(raw,observed_at=base+2,utilization=20),
                replace(raw,observed_at=base+3,utilization=None),
                replace(raw,observed_at=base+4,utilization=70,epoch="prior"),
                replace(raw,observed_at=base+5,utilization=90,controller="foreign-owner"),
                replace(raw,observed_at=base+6,utilization=95,ap_id="foreign-AP"),
                replace(raw,observed_at=base+3601,utilization=None),
                replace(raw,observed_at=base+3602,utilization=100)])
            doc=decode_package(build_radio_package(store,{"r":"owner"},base+1,base+3602,
                cutoff=base+3605,password="fixture",bindings={"r":("physical","validated")}),
                password="fixture")
            rows=doc["sections"]["hourly_quality"]
            self.assertEqual([r["window"] for r in rows],["partial_hour","partial_hour"])
            self.assertEqual([(r["observed"],r["valid"],r["average"],r["maximum"]) for r in rows],
                             [(3,2,10,20),(1,0,None,None)])
            self.assertEqual(rows[0]["radio"],doc["sections"]["radio"][0]["radio"])
            for row in rows:
                self.assertNotIn("coverage",row)
                self.assertNotIn("grade",row)
                self.assertNotIn("policy_version",row)
            self.assertEqual(doc["manifest"]["items"]["hourly_quality"]["status"],"derived_raw_partial")

            pending=replace(raw,observed_at=base+7,utilization=99)
            with store._db(store.root/"core.db") as db:
                db.execute("INSERT INTO pending VALUES(?,?,?,?)",store._encode(pending))
            with self.assertRaisesRegex(RuntimeError,"offline_raw_pending"):
                build_radio_package(store,{"r":"owner"},base+1,base+3602,
                    cutoff=base+3605,password="fixture",bindings={"r":("physical","validated")})

    def test_physical_ap_with_two_verified_radio_owners_counts_once(self):
        base=1797422400
        with TemporaryDirectory() as folder, Store(Path(folder),mode="diagnostic") as store:
            raw=Radio("physical:0","physical","private","owner-1","5GHz",44,base,
                      20,2,-90,0,source="aos8-cli-unvalidated",epoch="one")
            other=replace(raw,radio_id="physical:1",controller="owner-2",epoch="two")
            store.save_batch([raw,other])
            owners={raw.radio_id:raw.controller,other.radio_id:other.controller}
            proven={raw.radio_id:(raw.ap_id,raw.epoch),other.radio_id:(other.ap_id,other.epoch)}
            def read(bindings):
                return decode_package(build_radio_package(store,owners,base,base+1,cutoff=base+1,
                    encrypt=False,bindings=bindings))["sections"]["radio"]
            rows=read(proven)
            self.assertEqual(len({row["ap_id"] for row in rows}),1)
            self.assertEqual(len({row["wlc_id"] for row in rows}),2)
            self.assertEqual(len({row["radio"] for row in rows}),2)
            self.assertEqual(len({row["ap_id"] for row in read(None)}),2)

    def test_hourly_client_peaks_are_per_radio_clipped_and_preserve_zero_unknown(self):
        base=1797422400
        with TemporaryDirectory() as folder, Store(Path(folder),mode="diagnostic") as store:
            raw=Radio("physical:0","physical","private","owner","5GHz",44,base+1,
                      20,2,-90,0,source="aos8-cli-unvalidated",epoch="one")
            other=replace(raw,radio_id="physical:1",observed_at=base+4,clients=9)
            store.save_batch([raw,replace(raw,observed_at=base+2,clients=None),
                replace(raw,observed_at=base+3,clients=8,epoch="other"),
                replace(raw,observed_at=base+4,clients=99,controller="different"),
                replace(raw,observed_at=base+5,clients=100,ap_id="wrong"),
                replace(raw,observed_at=base+3601,clients=None),
                replace(raw,observed_at=base+3602,clients=200),
                other,replace(other,observed_at=base+5,clients=5,channel=52)])
            owners={raw.radio_id:raw.controller,other.radio_id:other.controller}
            proven={r.radio_id:(r.ap_id,r.epoch) for r in (raw,other)}
            doc=decode_package(build_radio_package(store,owners,base+1,base+3602,cutoff=base+3602,
                password="합성",bindings=proven),password="합성")
            peaks=doc["sections"]["hourly_client_peaks"]
            self.assertEqual(sorted((r["peak"],r["observed"],r["valid"]) for r in peaks if r["peak"] is not None),
                             [(0,2,1),(9,2,2)])
            self.assertEqual([(r["observed"],r["valid"]) for r in peaks if r["peak"] is None],[(1,0)])
            self.assertTrue(all(r["window"]=="partial_hour" for r in peaks))
            self.assertEqual(len({r["radio"] for r in peaks}),2)
            self.assertEqual(doc["manifest"]["items"]["hourly_client_peaks"]["status"],"derived_raw_partial")
