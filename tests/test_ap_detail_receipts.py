from dataclasses import asdict, replace
import json
import unittest

from awqm.ap_detail_adapter import Bindings,ClientBinding
from awqm.ap_detail_evidence import AP,Channel,RFFrame
from awqm.ap_detail_receipts import ReadScope,Received,from_receipts
from test_monitor_ap_list import AP as DEMO_NAME,ROW,fixture
from test_table_v2_client_neighbors import CLIENT_88,CLIENT_LEGEND,fixed_table


AP_ID=AP("g4","private-ap-identity")
SECRET=b"0"*32
RADIO="1"*32


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.scope=ReadScope(AP_ID,DEMO_NAME,"wlc-a","connection-epoch","verified-binding")
        self.station=CLIENT_88["MAC"],CLIENT_88["BSSID"]
        self.bind=Bindings(AP_ID,"wlc-a","counter-source-epoch",100,100,
                  {self.station:ClientBinding(RADIO,"joined","personal","realm/private-account")}, "tx_down",10)
        raw={**CLIENT_88,"Tx_Bytes":"250000","Rx_Bytes":"3000"}
        self.clients=Received(self.scope,100,1,"client_table",
                       fixed_table("Client Table",list(raw),[raw])+CLIENT_LEGEND)
        self.scan=Received(self.scope,101,2,"monitor_ap_list",fixture((ROW,)))
        self.rf=RFFrame(AP_ID,RADIO,100,Channel("5GHz",36,80),84,True)

    def test_parsed_and_bound_inputs_never_export_raw(self):
        data=from_receipts(self.scope,self.clients,self.bind,SECRET,expected_clients={self.station},
                           rf=self.rf,monitor=self.scan,scan_channel=self.rf.channel,
                           scan_at=101,seen_times={"02:00:00:00:00:01":101},managed=set(),inventory_coverage=(4,4))
        s,=data.clients
        self.assertEqual((s.down,s.up),(250000,3000))
        self.assertTrue(data.clients_complete)
        self.assertTrue(data.scan_complete)
        self.assertEqual(data.neighbors[0].last_seen_at,101)
        out=json.dumps(asdict(data),default=list)
        for value in ("private-account","Synthetic  Guest","DEMO-SSID",self.station[0],self.station[1]):
            self.assertNotIn(value,out)

    def test_receipt_scope_epoch_and_census_are_not_guessed(self):
        changed=replace(self.scope,connection_generation="new")
        with self.assertRaises(ValueError):
            from_receipts(changed,self.clients,self.bind,SECRET,expected_clients={self.station})
        report=from_receipts(self.scope,self.clients,self.bind,SECRET,expected_clients=None)
        self.assertFalse(report.clients_complete)
        self.assertEqual(report.clients,())
        report=from_receipts(self.scope,self.clients,self.bind,SECRET,expected_clients={self.station},
                             rf=self.rf,monitor=self.scan,scan_channel=self.rf.channel)
        self.assertFalse(report.scan_complete)
        self.assertIsNone(report.neighbors[0].last_seen_at)

    def test_monitor_failure_does_not_erase_independent_valid_traffic(self):
        bad=replace(self.scan,reply="malformed")
        report=from_receipts(self.scope,self.clients,self.bind,SECRET,expected_clients={self.station},
                             rf=self.rf,monitor=bad,scan_channel=self.rf.channel)
        self.assertTrue(report.clients_complete)
        self.assertFalse(report.scan_complete)
        self.assertEqual(report.neighbors,())
