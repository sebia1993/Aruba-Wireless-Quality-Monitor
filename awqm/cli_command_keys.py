"""Target-free controller command names shared by dispatch and diagnostics."""

# Private server-side capability; an HTTP/JSON string cannot request a role command.
ROLE_PROBE = object()
ROLE_COMMANDS = frozenset(("show roleinfo", "show switches"))
MM_QUERY = object()
MM_COMMANDS = frozenset(("show switches", "show vrrp"))
HANG_FAILURE_PROBE = object()
HANG_FAILURE_COMMANDS = frozenset(("show ap debug association-failure", "show ap remote debug association-failure"))

BASE_COMMANDS=frozenset(("show version","show hostname","show cpuload","show lc-cluster group-membership",
    "show lc-cluster load distribution ap","show lc-cluster load distribution client",
    "show ap radio-summary","show ap active details","show ap database long","show ap association",
    "show user-table","show user-table standby","show ap bss-table","show ap standby",
    "show memory","show datapath utilization","show ap uac-database"))
AP_COMMANDS=frozenset(("show ap debug client-table","show ap arm neighbors","show ap arm rf-summary","show ap arm history","show ap port status","show ap monitor ap-list"))
PROTECTED_CLUSTER_COMMANDS=frozenset(("show lc-cluster history","show lc-cluster heartbeat counters","show lc-cluster vlan-probe status"))
