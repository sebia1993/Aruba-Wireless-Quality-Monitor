"""AOS 8 Radio Summary unit contract, not a generic SNMP decoder.

The HPE AOS 8 CLI reference labels EIRP/MaxEIRP and NF as dBm and
U/I as percentages. WLSX-WLAN-MIB values are complementary observations:
an object-specific raw scale must be decoded before passing data here.
An ARM interference index is not a percentage and must not be substituted.
Noise bounds are AWQM's existing accepted range, not Aruba's legal limits.
The CLI contract specifies no EIRP bounds; require only finite signed dBm.
"""

RF_TX_EIRP_DBM = ("dBm", None)
RF_NOISE_DBM = ("dBm", (-130, 0))
RF_UTILIZATION_PERCENT = ("%", (0, 100))
RF_INTERFERENCE_PERCENT = ("%", (0, 100))
