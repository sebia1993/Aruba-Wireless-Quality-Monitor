import json
import unittest
from dataclasses import asdict,replace

from awqm.ap_detail_adapter import Bindings, ClientBinding, projection, monitor_rows
from awqm.ap_detail_evidence import AP, Channel, RFFrame


MAC="02:00:00:00:00:01"
BSS="02:00:00:00:00:02"
FOREIGN="02:00:00:00:00:03"
SCOPE=AP("four","opaque-AP")
KEY=b"x"*32
ROW={"client_mac":MAC,"bssid":BSS,"assoc_state":"associated","tx_bytes":17,
     "rx_bytes":40,"tx_packets":7,"rx_packets":11,"tx_rate":24,"rx_rate":36,
     "tx_retries":2,"ssid":"TEST-NET"}


class AdapterTests(unittest.TestCase):
    def binding(self,**kwargs):
        b=Bindings(SCOPE,"w1","receipt-epoch",100,110,{},None,10)
        return replace(b,stations={(MAC,BSS):ClientBinding("radio-key","join-epoch","personal",
                      "domain/fixture-user")},**kwargs)

    def test_private_source_is_not_published_and_mapping_is_explicit(self):
        samples,coherent=projection([ROW],self.binding(),KEY)
        self.assertTrue(coherent)
        s,=samples
        self.assertFalse(s.bytes_verified)
        self.assertEqual((s.down,s.up),(None,None))
        s,=projection([ROW],self.binding(direction="rx_down"),KEY)[0]
        self.assertEqual((s.down,s.up,s.at),(40,17,100))
        payload=json.dumps(asdict(s))
        for item in (MAC,BSS,"TEST-NET","fixture-user","domain","join-epoch"):
            self.assertNotIn(item,payload)

    def test_missing_join_or_late_identity_not_measured(self):
        self.assertEqual(projection([ROW|{"bssid":FOREIGN}],self.binding(),KEY),((),False))
        self.assertEqual(projection([ROW],self.binding(identity_at=111),KEY),((),False))

    def test_monitor_keys_match_inventory_without_assuming_detection_time(self):
        row={"bssid":FOREIGN,"band":"5GHz","channel":44,"radio_raw":"5GHz/44/20MHz/HE",
             "curr_snr_raw":23,"essid":"PRIVATE-SSID"}
        frame=RFFrame(SCOPE,"r5",100,Channel("5GHz",36,80),80,True)
        result,managed=monitor_rows([row],frame,KEY,{FOREIGN},seen_times={})
        n,=result
        self.assertIn(n.key,managed)
        self.assertIsNone(n.last_seen_at)
        self.assertNotIn("PRIVATE",repr(result))
        result,_=monitor_rows([row],frame,KEY,set(),seen_times={FOREIGN:99})
        self.assertEqual(result[0].last_seen_at,99)
