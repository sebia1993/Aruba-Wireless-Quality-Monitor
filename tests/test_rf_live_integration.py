"""End-to-end Cluster RF live integration, lifecycle, masking, and UI/XLSX/HTML parity tests."""
from collections import namedtuple
from datetime import datetime, timedelta
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from awqm.aos8 import ControllerSnapshot, active_details, inventory, radio_summary
from awqm.cluster import MEMBERSHIP, ClusterMonitor, group_membership
from awqm.diagnostic_exports import prepare_export
from awqm.diagnostic_view import DiagnosticView
from awqm.engine import Engine
from awqm.model import Radio
from awqm.maintenance import Maintenance, restore_new, verified_backup
from awqm.operations_overview import summarize
from awqm.operations_queries import local_path, query_fields, read_query
from awqm.retention import Retention
from awqm.rf_metrics import Sample
from awqm.rf_reports import SHEET
from awqm.rf_service import export_rf_report, list_rf_groups, query_rf_radio_detail, query_rf_rankings
from awqm.rf_store import RFCollector, RFStore
from awqm.service_config import Config, Target
from awqm.service_runtime import load_cluster_aliases
from awqm.storage import Store
from awqm.worker import ControllerWorker

Usage = namedtuple("Usage", "total used free")
NORMAL_DISK = lambda _p: Usage(500 * 1024**3, 100 * 1024**3, 400 * 1024**3)
TARGETS_6 = {
    "WLC-1": "192.0.2.1",
    "WLC-2": "192.0.2.2",
    "WLC-3": "192.0.2.3",
    "WLC-4": "192.0.2.4",
    "WLC-5": "192.0.2.5",
    "WLC-6": "192.0.2.6",
}
GROUP_A = ("WLC-1", "WLC-2", "WLC-3", "WLC-4")
GROUP_B = ("WLC-5", "WLC-6")


def _cluster_frame(slot, members, at, *, targets=TARGETS_6, alias=None):
    rows = [
        "Cluster Info Table",
        "------------------",
        "Type IPv4 Address Priority Connection-Type STATUS",
        "---- --------------- -------- --------------- ------",
        f"self {alias or targets[slot]} 128 N/A CONNECTED (Member)",
    ]
    for peer in members:
        if peer != slot:
            rows.append(f"peer {targets[peer]} 128 L2-Connected CONNECTED (Member)")
    return {
        "connected": True,
        "disabled": (),
        "readings": {
            MEMBERSHIP: SimpleNamespace(
                observed_at=at, status="success", data=group_membership("\n".join(rows))
            )
        },
    }


def _aos_table(title, fields, rows, footer):
    widths = [max(len(k), *(len(str(r[i])) for r in rows), 1) + 3 for i, k in enumerate(fields)]
    def line(values):
        return "".join(str(v).ljust(w) for v, w in zip(values, widths)).rstrip()
    return "\n".join([title, "-" * len(title), line(fields), line(["-" * (w - 3) for w in widths]), *[line(r) for r in rows], footer])


def _make_snapshot(ctrl, ap_name, ap_ip, mac, at, *, util_5=88, clients_5=42, util_24=25, clients_24=0,
                   channel_5=44, anchor_at=None, direct_clients=True):
    inv = _aos_table(
        "AP Database",
        ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Standby IP", "Wired MAC Address", "Serial #"],
        [[ap_name, "grp1", "535", ap_ip, "Up 1d", "192.0.2.250", "0.0.0.0", mac, "SER1"]],
        "Total APs:1",
    )
    act = _aos_table(
        "Active AP Table",
        ["Name", "IP Address", "Cluster Role", "Radio 0 Band Ch/EIRP/MaxEIRP/Clients", "Radio 1 Band Ch/EIRP/MaxEIRP/Clients"],
        [[ap_name, ap_ip, "A", f"AP:5GHz-HE:{channel_5}+/18/24/{clients_5}", f"AP:2.4GHz-HE:6/12/20/{clients_24}"]],
        "Num APs:1",
    )
    rf = _aos_table(
        "APs Radios information",
        ["Name", "Group", "AP Type", "IP Address", "Band", "Mode", "EIRP/MaxEIRP", "NF/U/I", "TD", "TM", "TC"],
        [
            [ap_name, "grp1", "535", ap_ip, "5", f"AP:{channel_5}+", "18/24", f"-94/ {util_5}/ 5", "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"],
            [ap_name, "grp1", "535", ap_ip, "2.4", "AP:6", "12/20", f"-96/ {util_24}/ 2", "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"],
        ],
        "Total Radios:2",
    )
    parsed_rf = radio_summary(rf)
    if direct_clients:
        parsed_rf[0]["clients"] = clients_5
        parsed_rf[0]["clients_reported"] = True
        parsed_rf[1]["clients"] = clients_24
        parsed_rf[1]["clients_reported"] = True
    return ControllerSnapshot(
        ctrl, at, inventory(inv), active_details(act), parsed_rf,
        anchor_at=at if anchor_at is None else anchor_at,
        inventory_at=at,
    )


class _TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self._table = None
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append("".join(self._cell))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None


def _read_xlsx_sheet_cells(xlsx_bytes, sheet_idx):
    ns = {"x": SHEET}
    with ZipFile(BytesIO(xlsx_bytes)) as z:
        assert z.testzip() is None
        root = ET.fromstring(z.read(f"xl/worksheets/sheet{sheet_idx}.xml"))
        assert root.find(".//x:f", ns) is None
        rows = []
        for row_el in root.findall(".//x:sheetData/x:row", ns):
            vals = []
            for c in row_el.findall("x:c", ns):
                t = c.get("t")
                s = c.get("s")
                if t == "inlineStr":
                    txt = c.find("x:is/x:t", ns).text or ""
                    vals.append(txt)
                else:
                    v_txt = c.find("x:v", ns).text
                    if s == "1":
                        dt = datetime(1899, 12, 30) + timedelta(days=float(v_txt))
                        vals.append(dt.strftime("%Y-%m-%d %H:%M:%S"))
                    else:
                        vals.append(v_txt)
            rows.append(vals)
        return rows


class RFLiveIntegrationTests(unittest.TestCase):
    def test_live_engine_4_plus_2_same_ap_name_isolation_and_zero_extra_ssh(self):
        ssh_connects = 0

        def forbidden_connect():
            nonlocal ssh_connects
            ssh_connects += 1
            raise AssertionError("RF collection must not trigger extra SSH")

        now = 1700100000
        with tempfile.TemporaryDirectory() as td:
            with Store(Path(td) / "data", mode="diagnostic") as store:
                workers = [
                    ControllerWorker(slot, forbidden_connect, mode="standard", enable_cluster=True)
                    for slot in TARGETS_6
                ]
                proofs = {slot: f"SHA256:hostkey-{slot}" for slot in TARGETS_6}
                collector = RFCollector(
                    store, TARGETS_6, site="campus",
                    proof_provider=lambda slot, _ip: proofs[slot],
                )
                engine = Engine(
                    workers, store, site="campus", wall=lambda: now,
                    cluster_monitor=ClusterMonitor(TARGETS_6),
                    rf_collector=collector,
                )
                try:
                    snap_a = _make_snapshot(
                        "WLC-1", "AP-1F-01", "192.0.2.101", "02:00:00:00:aa:01", now,
                        util_5=88, clients_5=42, util_24=21, clients_24=0, channel_5=44,
                    )
                    snap_b = _make_snapshot(
                        "WLC-5", "AP-1F-01", "192.0.2.201", "02:00:00:00:bb:01", now,
                        util_5=31, clients_5=0, util_24=14, clients_24=5, channel_5=149,
                    )
                    ext = {}
                    for slot in GROUP_A:
                        ext[slot] = (None, snap_a if slot == "WLC-1" else None, None, None,
                                     _cluster_frame(slot, GROUP_A, now), None)
                    for slot in GROUP_B:
                        ext[slot] = (None, snap_b if slot == "WLC-5" else None, None, None,
                                     _cluster_frame(slot, GROUP_B, now), None)

                    res1 = engine.pulse(external_frames=ext)
                    self.assertIsNone(engine.error)
                    self.assertEqual(res1["rf_ingest"]["groups_confirmed"], 2)
                    self.assertEqual(res1["rf_ingest"]["inserted"], 8)
                    self.assertEqual(ssh_connects, 0)

                    # Change-gated idle pulse performs zero duplicate work
                    res2 = engine.pulse(external_frames={})
                    self.assertEqual(res2["rf_ingest"], res1["rf_ingest"])
                    self.assertEqual(ssh_connects, 0)

                    view = DiagnosticView(store, lambda: now)
                    view.publish(res1, engine.published_radios, available=True)

                    groups_res = list_rf_groups(
                        view,
                        display_groups={"WLC-1": "본관", "WLC-2": "본관", "WLC-3": "본관", "WLC-4": "본관",
                                        "WLC-5": "별관", "WLC-6": "별관"},
                        registered_controllers=tuple(TARGETS_6),
                    )
                    self.assertEqual(groups_res["group_count"], 2)
                    by_label = {g["label"]: g for g in groups_res["groups"]}
                    self.assertEqual(set(by_label), {"본관", "별관"})
                    gid_a = by_label["본관"]["group"]
                    gid_b = by_label["별관"]["group"]
                    self.assertEqual(by_label["본관"]["current"]["utilization"]["value"],88)
                    self.assertEqual(by_label["별관"]["current"]["utilization"]["value"],31)
                    self.assertEqual(by_label["별관"]["current"]["clients"]["value"],0)
                    self.assertEqual(by_label["본관"]["top_interference"]["value"],5)
                    self.assertIsNone(by_label["본관"]["current"]["group_clients"])

                    rank_a = query_rf_rankings(view, group=gid_a, band="5GHz", preset="24h")
                    rank_b = query_rf_rankings(view, group=gid_b, band="5GHz", preset="24h")
                    self.assertEqual(len(rank_a["utilization"]), 1)
                    self.assertEqual(len(rank_b["utilization"]), 1)
                    self.assertEqual(rank_a["utilization"][0]["utilization"]["max"], 88)
                    self.assertEqual(rank_a["clients"][0]["clients"]["max"], 42)
                    self.assertEqual(rank_a["interference"][0]["interference"]["mean"], 5)
                    self.assertEqual(rank_a["current_channels"], [{"channel":44,"count":1}])
                    # The 4+2 ranking fixtures do not need a general Radio publication.
                    # Independently publish two known physical Radio rows and exercise the HTTP read projection.
                    page_samples = [
                        Radio(radio_id="campus:02:00:00:00:ac:01:0",ap_id="campus:02:00:00:00:ac:01",
                              ap_name="AP-TEST-A",controller="WLC-1",band="5GHz",channel=44,
                              utilization=80,interference=4,noise=-90,clients=32,observed_at=now,source="aos8-cli-unvalidated"),
                        Radio(radio_id="campus:02:00:00:00:ac:02:0",ap_id="campus:02:00:00:00:ac:02",
                              ap_name="AP-TEST-B",controller="WLC-5",band="5GHz",channel=149,
                              utilization=40,interference=2,noise=-94,clients=0,observed_at=now,source="aos8-cli-unvalidated"),
                    ]
                    store.save_batch(page_samples)
                    page_view=DiagnosticView(store,lambda:now, selected_controllers=("WLC-1", "WLC-5"))
                    page_view.publish({},current=[(r.radio_id,now) for r in page_samples])
                    status, radios = read_query(local_path("/api/radios?q=AP-TEST&page=1&sort=clients&rf_group="+gid_b),
                                                page_view, lambda *_:None)
                    self.assertEqual(status,200)
                    self.assertEqual({row["controller"] for row in radios["rows"]},{"WLC-5"})
                    self.assertEqual(radios["registered_controllers"], ["WLC-1", "WLC-5"])
                    only_5=[row for row in radios["rows"] if row["band"]=="5GHz"]
                    self.assertEqual(only_5[0]["clients"],0)
                    self.assertTrue(only_5[0]["ap_token"])
                    self.assertEqual(rank_b["utilization"][0]["utilization"]["max"], 31)
                    self.assertEqual(rank_b["clients"][0]["clients"]["max"], 0)
                    self.assertFalse(rank_a["location_filter_available"])

                    tok_a = rank_a["utilization"][0]["radio_token"]
                    tok_b = rank_b["utilization"][0]["radio_token"]
                    self.assertNotEqual(tok_a, tok_b)

                    # U01: Foreign group radio detail returns 404 via operations_queries
                    audit_events = []
                    status, body = read_query(
                        local_path(f"/api/rf/radio?group={gid_a}&id={tok_b}&band=5GHz&preset=24h"),
                        view, lambda e, t=None: audit_events.append((e, t)),
                    )
                    self.assertEqual(status, 404)
                    self.assertEqual(body["error"], "unknown_rf_radio")

                    # Valid same-group radio detail returns 200 without raw MAC/IP
                    status_ok, detail_a = read_query(
                        local_path(f"/api/rf/radio?group={gid_a}&id={tok_a}&band=5GHz&preset=24h"),
                        view, lambda e, t=None: audit_events.append((e, t)),
                    )
                    self.assertEqual(status_ok, 200)
                    dumped = json.dumps(detail_a, ensure_ascii=False)
                    self.assertNotIn("02:00:00:00:aa:01", dumped)
                    self.assertNotIn("192.0.2.", dumped)

                    # Cross-group controller filter fails closed with ValueError (400)
                    with self.assertRaisesRegex(ValueError, "controller not in RF group"):
                        query_rf_rankings(view, group=gid_a, band="5GHz", controller="WLC-5")
                    # Unavailable location filter fails closed
                    with self.assertRaisesRegex(ValueError, "location filter unavailable"):
                        query_rf_rankings(view, group=gid_a, band="5GHz", location="1F")

                    # Overview includes rf_clusters without extra SSH
                    ov = summarize(view, {}, source="service", registered_controllers=tuple(TARGETS_6))
                    self.assertEqual(ov["rf_clusters"]["group_count"], 2)
                    self.assertEqual(ssh_connects, 0)
                finally:
                    engine.close()

    def test_g03_g04_g05_outage_unconfirmed_slot_reuse_key_change_and_aliases(self):
        now = 1700200000
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            targets = tuple(Target(k, v, "ro", root / "kh") for k, v in TARGETS_6.items())
            cfg = Config(root, "svc", "campus", root / "kh", targets)

            # Valid alias config
            (cfg_dir / "cluster-aliases.json").write_text(
                json.dumps({"version": 1, "aliases": {"WLC-1": "198.51.100.1"}}), encoding="utf-8"
            )
            self.assertEqual(load_cluster_aliases(cfg), {"WLC-1": "198.51.100.1"})

            # Malformed / duplicate / unknown slot fails closed
            (cfg_dir / "cluster-aliases.json").write_text(
                json.dumps({"version": 1, "aliases": {"WLC-99": "198.51.100.2"}}), encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                load_cluster_aliases(cfg)
            (cfg_dir / "cluster-aliases.json").write_text(
                json.dumps({"version": 1, "aliases": {"WLC-1": "192.0.2.2"}}), encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                load_cluster_aliases(cfg)

            with Store(root / "data", mode="diagnostic") as store:
                rf = RFStore(store)
                t_all = {**TARGETS_6, "WLC-7": "192.0.2.7", "WLC-HA1": "192.0.2.8", "WLC-HA2": "192.0.2.9"}
                regs = {k: (ip, f"SHA256:k1-{k}") for k, ip in t_all.items()}
                inst, _ = rf.sync_registrations(regs, active_slots=set(t_all), now=now)
                frames = {
                    **{s: _cluster_frame(s, GROUP_A, now, targets=t_all) for s in GROUP_A},
                    **{s: _cluster_frame(s, GROUP_B, now, targets=t_all) for s in GROUP_B},
                    # Standalone WLC-7 reports only itself; HA1/HA2 have no cluster membership
                    "WLC-7": _cluster_frame("WLC-7", ("WLC-7",), now, targets=t_all),
                }
                snaps = [
                    _make_snapshot("WLC-1", "AP-A1", "192.0.2.11", "02:00:00:00:01:01", now, util_5=70, clients_5=10),
                    _make_snapshot("WLC-2", "AP-A2", "192.0.2.12", "02:00:00:00:01:02", now, util_5=60, clients_5=12),
                    _make_snapshot("WLC-3", "AP-A3", "192.0.2.13", "02:00:00:00:01:03", now, util_5=50, clients_5=14),
                    _make_snapshot("WLC-4", "AP-A4", "192.0.2.14", "02:00:00:00:01:04", now, util_5=40, clients_5=16),
                ]
                rf.ingest(targets=t_all, instances=inst, frames=frames, snapshots=snaps, now=now, site="campus")
                view = DiagnosticView(store, lambda: now + 60)
                view.publish({"published_at": now}, current=(), available=True)

                # WLC-7, WLC-HA1, WLC-HA2 remain unconfirmed, never merged into Group A or B
                glist = list_rf_groups(view, registered_controllers=tuple(t_all))
                self.assertEqual(glist["group_count"], 2)
                unconf_slots = {u["slot"]: u["reason"] for u in glist["unconfirmed_controllers"]}
                self.assertEqual(set(unconf_slots), {"WLC-7", "WLC-HA1", "WLC-HA2"})
                self.assertEqual(unconf_slots["WLC-7"], "single_report_only")
                self.assertEqual(unconf_slots["WLC-HA1"], "membership_missing")

                # Partial outage: WLC-4 unresponsive at now + 60 -> 3/4 observed, group UUID preserved
                gid_a = next(g["group"] for g in glist["groups"] if g["confirmed_members"] == 4)
                frames_outage = {s: _cluster_frame(s, GROUP_A, now + 60, targets=t_all) for s in GROUP_A[:3]}
                snaps_outage = [
                    _make_snapshot("WLC-1", "AP-A1", "192.0.2.11", "02:00:00:00:01:01", now + 60, util_5=85, clients_5=20),
                    _make_snapshot("WLC-2", "AP-A2", "192.0.2.12", "02:00:00:00:01:02", now + 60, util_5=78, clients_5=15),
                    _make_snapshot("WLC-3", "AP-A3", "192.0.2.13", "02:00:00:00:01:03", now + 60, util_5=65, clients_5=10),
                ]
                rf.ingest(targets=t_all, instances=inst, frames=frames_outage, snapshots=snaps_outage, now=now + 60, site="campus")
                rank_partial = query_rf_rankings(
                    view, group=gid_a, band="5GHz", preset="custom", start=now + 30, end=now + 120,
                )
                self.assertEqual(rank_partial["coverage"]["members"], 4)
                self.assertEqual(rank_partial["coverage"]["observed_members"], 3)
                # M05: partial 3/4 window does NOT claim complete group peak
                self.assertEqual(rank_partial["group_client_peak"]["status"], "partial_only")
                self.assertIsNone(rank_partial["group_client_peak"]["max"])
                self.assertEqual(rank_partial["group_client_peak"]["partial_max"], 45)

                # Hardware/SSH host-key change on WLC-4 -> new generation retires old one cleanly (G04)
                old_gen4 = inst["WLC-4"]
                regs_replaced = {**regs, "WLC-4": (t_all["WLC-4"], "SHA256:new-hardware-WLC-4")}
                inst2, retired2 = rf.sync_registrations(regs_replaced, active_slots=set(t_all), now=now + 120)
                self.assertIn(old_gen4, retired2)
                self.assertNotEqual(inst2["WLC-4"], old_gen4)
                frames_replaced = {s: _cluster_frame(s, GROUP_A, now + 120, targets=t_all) for s in GROUP_A}
                rf.ingest(targets=t_all, instances=inst2, frames=frames_replaced, snapshots=[], now=now + 120, site="campus")
                gdetails = {g["group"]: g for g in rf.group_details()}
                self.assertIn(gid_a, gdetails)
                self.assertIn(inst2["WLC-4"], gdetails[gid_a]["member_generations"])
                self.assertNotIn(old_gen4, gdetails[gid_a]["member_generations"])

                # Slot removal via forget_slot retires active generation
                forgotten = rf.forget_slot("WLC-4", now=now + 180)
                self.assertEqual(forgotten, inst2["WLC-4"])

    def test_m05_aligned_group_client_peak_never_sums_separate_timestamps(self):
        base = 1700300000
        with tempfile.TemporaryDirectory() as td:
            with Store(Path(td) / "data", mode="diagnostic") as store:
                rf = RFStore(store)
                t2 = {"WLC-5": "192.0.2.5", "WLC-6": "192.0.2.6"}
                inst, _ = rf.sync_registrations({k: (v, "fp-" + k) for k, v in t2.items()}, active_slots=set(t2), now=base)
                frames = {s: _cluster_frame(s, GROUP_B, base, targets=t2) for s in GROUP_B}
                # At t=base: WLC-5 has 40, WLC-6 has 10 -> concurrent total = 50
                # At t=base+120: WLC-5 has 15, WLC-6 has 40 -> concurrent total = 55 (true peak!)
                # Sum of individual Radio maxes would falsely be 40+40=80!
                snaps1 = [
                    _make_snapshot("WLC-5", "AP-B1", "192.0.2.51", "02:00:00:00:05:01", base, util_5=50, clients_5=40),
                    _make_snapshot("WLC-6", "AP-B2", "192.0.2.52", "02:00:00:00:05:02", base, util_5=40, clients_5=10),
                ]
                snaps2 = [
                    _make_snapshot("WLC-5", "AP-B1", "192.0.2.51", "02:00:00:00:05:01", base + 120, util_5=60, clients_5=15),
                    _make_snapshot("WLC-6", "AP-B2", "192.0.2.52", "02:00:00:00:05:02", base + 120, util_5=82, clients_5=40),
                ]
                rf.ingest(targets=t2, instances=inst, frames=frames, snapshots=snaps1, now=base, site="campus")
                rf.ingest(targets=t2, instances=inst, frames={s: _cluster_frame(s, GROUP_B, base + 120, targets=t2) for s in GROUP_B},
                          snapshots=snaps2, now=base + 120, site="campus")
                gid = rf.group_details()[0]["group"]
                view = DiagnosticView(store, lambda: base + 150)
                ranked = query_rf_rankings(view, group=gid, band="5GHz", preset="custom", start=base, end=base + 200)
                gcp = ranked["group_client_peak"]
                self.assertEqual(gcp["status"], "complete")
                self.assertEqual(gcp["max"], 55)
                self.assertEqual(gcp["at"], base + 120)

    def test_7d_raw_is_retained_without_approval_and_rollups_restore(self):
        day0 = 1700006400  # aligned to 86400
        now = day0 + 10 * 86400 + 3600  # 10 days later -> day0 is >7d old
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_root = root / "data"
            bak_root = root / "backup"
            with Store(data_root, mode="diagnostic") as store:
                rf = RFStore(store)
                t2 = {"WLC-5": "192.0.2.5", "WLC-6": "192.0.2.6"}
                inst, _ = rf.sync_registrations({k: (v, "fp-" + k) for k, v in t2.items()}, active_slots=set(t2), now=day0)
                frames0 = {s: _cluster_frame(s, GROUP_B, day0, targets=t2) for s in GROUP_B}
                snaps0 = [
                    _make_snapshot("WLC-5", "AP-OLD-1", "192.0.2.61", "02:00:00:00:06:01", day0 + 60, util_5=92, clients_5=33),
                    _make_snapshot("WLC-6", "AP-OLD-2", "192.0.2.62", "02:00:00:00:06:02", day0 + 60, util_5=45, clients_5=11),
                ]
                rf.ingest(targets=t2, instances=inst, frames=frames0, snapshots=snaps0, now=day0 + 60, site="campus")
                gid = rf.group_details()[0]["group"]

                # Retention without backup holds raw deletion
                ret = Retention(store, bak_root)
                held_res = ret.run(now)
                self.assertEqual(held_res["rf_cluster_retention"]["status"], "verified_backup_required")

                # The new operator-consent contract keeps scheduled rollups
                # independent from any automatic deletion or backup.
                maint = Maintenance(store, bak_root, clock=lambda: now, usage=NORMAL_DISK, retention=ret)
                m_state = maint.tick(force=True)
                self.assertEqual(m_state["status"], "ok")
                self.assertEqual(m_state["retention"],"manual_approval_required")
                self.assertNotIn("last_backup",m_state)
                self.assertEqual(list(bak_root.iterdir()),[])

                # Day0 raw remains without per-action consent; 30d rollups still compute the exact 92% / 33 clients.
                with store._db(rf.path) as db:
                    raw_left = db.execute("SELECT COUNT(*) FROM rf_raw_v1 WHERE sample_at<?", (day0 + 86400,)).fetchone()[0]
                self.assertGreater(raw_left,0)

                view = DiagnosticView(store, lambda: now)
                post = query_rf_rankings(view, group=gid, band="5GHz", preset="30d")
                self.assertEqual(post["utilization"][0]["utilization"]["max"], 92)
                self.assertEqual(post["clients"][0]["clients"]["max"], 33)

                # Backup & restore preserves 30d rankings
                snap_bak = verified_backup(store, root / "snap-bak", include_aggregates=False)
            restored = restore_new(snap_bak, root / "restored")
            with Store(restored, mode="diagnostic") as rstore:
                rview = DiagnosticView(rstore, lambda: now, key=view.key)
                rpost = query_rf_rankings(rview, group=gid, band="5GHz", preset="30d")
                self.assertEqual(rpost["utilization"], post["utilization"])
                self.assertEqual(rpost["clients"], post["clients"])

    def test_business_rankings_and_exports_share_exact_kst_boundaries(self):
        from urllib.parse import urlsplit
        from datetime import timezone

        morning = int(datetime(2026,12,10,23,0,tzinfo=timezone.utc).timestamp())  # Fri 08:00 KST
        with tempfile.TemporaryDirectory() as td, Store(Path(td)/"data",mode="diagnostic") as store:
            rf=RFStore(store)
            targets={slot:TARGETS_6[slot] for slot in GROUP_B}
            instances,_ = rf.sync_registrations({slot:(ip,"fp-"+slot) for slot,ip in targets.items()},
                                                 active_slots=set(targets),now=morning-120)
            for delta,label,level in ((-60,"OFF-HOURS",99),(0,"ON-HOURS",55)):
                at=morning+delta
                snaps=[_make_snapshot(slot,label+str(n),f"192.0.2.{91+n}",
                       f"02:00:00:00:07:{81+n:02x}",at,util_5=level) for n,slot in enumerate(GROUP_B)]
                frames={slot:_cluster_frame(slot,GROUP_B,at,targets=targets) for slot in GROUP_B}
                rf.ingest(targets=targets,instances=instances,frames=frames,snapshots=snaps,now=at,site="campus")
            group=rf.group_details()[0]["group"]
            view=DiagnosticView(store,lambda:morning+120)
            base=f"group={group}&band=5GHz&preset=custom&start={morning-120}&end={morning+60}"
            def query(flag=""):
                return read_query(urlsplit("/api/rf/rankings?"+base+flag),view,lambda *_:None)[1]
            self.assertEqual(query()["utilization"][0]["utilization"]["max"],99)
            result=query("&biz_hours=1")
            self.assertIs(result["business_hours"],True)
            for key in ("utilization","clients","interference"):
                self.assertTrue(result[key],key)
                self.assertNotIn("OFF-HOURS",str(result[key]))
            for fmt in ("csv","xlsx"):
                _,_,render=prepare_export("/api/rf/export."+fmt+"?"+base+"&scope=all&biz_hours=1",
                                          "operator",view,query_fields)
                payload=render()[2]
                text=payload.decode("utf-8-sig") if fmt=="csv" else str(
                    _read_xlsx_sheet_cells(payload,1)+_read_xlsx_sheet_cells(payload,2))
                self.assertIn("평일 08:00~17:00 KST",text)
                self.assertIn("ON-HOURS",text)
                self.assertNotIn("OFF-HOURS",text)
            for invalid in ("&biz_hours=0","&biz_hours=1&biz_hours=1"):
                with self.assertRaises(ValueError):
                    query(invalid)

    def test_exact_cell_by_cell_parity_ui_xlsx_html_and_masking(self):
        now = 1700400000
        with tempfile.TemporaryDirectory() as td:
            with Store(Path(td) / "data", mode="diagnostic") as store:
                rf = RFStore(store)
                t2 = {"WLC-5": "192.0.2.5", "WLC-6": "192.0.2.6"}
                inst, _ = rf.sync_registrations({k: (v, "fp-" + k) for k, v in t2.items()}, active_slots=set(t2), now=now)
                frames = {s: _cluster_frame(s, GROUP_B, now, targets=t2) for s in GROUP_B}
                # Include formula-like AP name (=AP-TEST), explicit 0 clients, and active_details anchor
                snaps = [
                    _make_snapshot("WLC-5", "=AP-FORMULA", "192.0.2.71", "02:00:00:00:07:01", now, util_5=87, clients_5=0, direct_clients=True),
                    _make_snapshot("WLC-6", "AP-NORMAL", "192.0.2.72", "02:00:00:00:07:02", now, util_5=53, clients_5=19, direct_clients=False, anchor_at=now - 20),
                ]
                rf.ingest(targets=t2, instances=inst, frames=frames, snapshots=snaps, now=now, site="campus")
                gid = rf.group_details()[0]["group"]
                view = DiagnosticView(store, lambda: now)
                view.publish({"published_at": now}, current=(), available=True)

                ranked = query_rf_rankings(view, group=gid, band="5GHz", preset="24h", top=10, role="viewer")
                _, _, render_xlsx = prepare_export(
                    f"/api/rf/export.xlsx?group={gid}&band=5GHz&preset=24h&top=10",
                    "viewer", view, query_fields,
                )
                _, _, render_html = prepare_export(
                    f"/api/rf/export.html?group={gid}&band=5GHz&preset=24h&top=10",
                    "viewer", view, query_fields,
                )
                import csv
                from io import StringIO

                def scoped(fmt, scope):
                    return prepare_export(f"/api/rf/export.{fmt}?group={gid}&band=5GHz"
                        f"&preset=custom&start={now-60}&end={now+1}&top=10"
                        f"&controller=WLC-5&scope={scope}", "viewer", view, query_fields)[2]()

                mime, filename, filtered = scoped("csv", "filtered")
                self.assertEqual(mime, "text/csv; charset=utf-8")
                self.assertTrue(filename.endswith(".csv"))
                filtered_text = filtered.decode("utf-8-sig")
                full_text = scoped("csv", "all")[2].decode("utf-8-sig")
                self.assertNotIn("AP-NORMAL", filtered_text)
                self.assertIn("AP-NORMAL", full_text)
                self.assertIn("'=AP-FORMULA", full_text)
                self.assertRegex(full_text, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} KST")
                rows = list(csv.reader(StringIO(full_text)))
                self.assertIn(["내보내기 범위", "선택 그룹·대역·기간 전체"], rows)
                for val in ("192.0.2.", "02:00:00:00:07:02", inst["WLC-6"]):
                    self.assertNotIn(val, full_text)
                self.assertNotIn("AP-NORMAL", str(_read_xlsx_sheet_cells(scoped("xlsx", "filtered")[2], 2)))
                self.assertIn("AP-NORMAL", str(_read_xlsx_sheet_cells(scoped("xlsx", "all")[2], 2)))
                with self.assertRaises(ValueError):
                    scoped("csv", "invalid")
                from unittest.mock import patch
                from awqm.rf_metrics import RF_EXPORT_ROW_CAP

                real_rank = RFStore.rank
                def over_capacity(instance, **kwargs):
                    accepted = real_rank(instance, **kwargs)
                    self.assertEqual(kwargs["top"],RF_EXPORT_ROW_CAP+1)
                    accepted["utilization"] *= RF_EXPORT_ROW_CAP+1
                    return accepted

                with patch.object(RFStore, "rank", over_capacity):
                    with self.assertRaisesRegex(ValueError, "exceeds complete scope"):
                        scoped("csv", "all")
                mime_x, fname_x, xlsx_bytes = render_xlsx()
                mime_h, fname_h, html_bytes = render_html()
                self.assertEqual(mime_x, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.assertTrue(fname_x.endswith(".xlsx"))
                self.assertEqual(mime_h, "text/html; charset=utf-8")
                self.assertTrue(fname_h.endswith(".html"))

                # Zero raw MAC/IP/generation UUID leakage
                html_text = html_bytes.decode("utf-8")
                for secret_str in ("02:00:00:00:07:01", "02:00:00:00:07:02", "192.0.2.", inst["WLC-5"], inst["WLC-6"]):
                    self.assertNotIn(secret_str, html_text)
                    self.assertNotIn(secret_str, json.dumps(ranked))

                parser = _TableParser()
                parser.feed(html_text)
                self.assertEqual(len(parser.tables), 4)

                for sheet_idx, metric_key in ((2, "utilization"), (3, "clients"), (4, "interference")):
                    xlsx_rows = _read_xlsx_sheet_cells(xlsx_bytes, sheet_idx)
                    html_rows = parser.tables[sheet_idx - 1]
                    self.assertEqual(xlsx_rows, html_rows)
                    # Verify exact parity with ranked API payload cell-for-cell
                    api_rows = ranked[metric_key]
                    self.assertEqual(len(xlsx_rows) - 1, len(api_rows))
                    for row_idx, item in enumerate(api_rows, 1):
                        m = item[metric_key]
                        pk = m["peak"]
                        peer = pk["peer"] if pk else None
                        expected = [
                            item["display_name"],
                            str(m["count"]),
                            "미측정" if m["current"] is None else str(m["current"]),
                            "미측정" if m["mean"] is None else str(m["mean"]),
                            "미측정" if m["max"] is None else str(m["max"]),
                            pk["at_kst"] if pk else "미측정",
                            "미측정" if (not pk or pk["channel"] is None) else str(pk["channel"]),
                            "미측정" if (not peer or peer["value"] is None) else str(peer["value"]),
                            peer["at_kst"] if (peer and peer["at_kst"]) else "미측정",
                            "미측정" if m["p95"] is None else str(m["p95"]),
                            pk["controller"] if (pk and pk["controller"]) else "미측정",
                            pk["source_label"] if (pk and pk["source_label"]) else "미측정",
                            peer["source_label"] if (peer and peer["source_label"]) else "미측정",
                            str(item.get("congested_seconds","미측정")),
                            str(item.get("observed_seconds","미측정")),
                        ]
                        self.assertEqual(xlsx_rows[row_idx], expected)


if __name__ == "__main__":
    unittest.main()
