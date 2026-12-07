"""Translate previously authorized local worker receipts; never issue commands.

D06 stays out of the live command allowlist. A site-specific producer must
prove independent RF timing, bounded full receipts and field approval
before submitting measurements; the test producer uses authored fixture data.
"""
from dataclasses import dataclass

from .aos8 import ParseError
from .ap_detail_adapter import monitor_rows, projection
from .ap_detail_cycle import Packet
from .ap_detail_evidence import AP
from .cli_response import offline_context
from .client import client_table
from .collector import AP as SAFE_AP_NAME
from .monitor_ap_list import monitor_ap_list


@dataclass(frozen=True)
class ReadScope:
    ap: AP
    name: str
    controller: str
    connection_generation: str
    binding: str


@dataclass(frozen=True)
class Received:
    scope: ReadScope
    received_at: int
    sequence: int
    operation: str
    reply: str


def _matches(scope, reading, operation):
    return (type(reading) is Received and reading.scope==scope and reading.operation==operation
            and type(reading.received_at) is type(reading.sequence) is int
            and reading.received_at>=0 and reading.sequence>0 and type(reading.reply) is str
            and len(reading.reply)<=512_000)


def from_receipts(scope, clients, binding, key, *, expected_clients, rf=None, monitor=None,
                  scan_channel=None, scan_at=None, seen_times=None, managed=(), inventory_coverage=(0,0)):
    """Follow client census and RF evidence separately, allowing one to be unavailable."""
    if (not all((scope.controller,scope.connection_generation,scope.binding))
            or not SAFE_AP_NAME.fullmatch(scope.name) or not _matches(scope,clients,"client_table")
            or binding.ap!=scope.ap or binding.controller!=scope.controller or binding.received_at!=clients.received_at
            or (rf is not None and rf.ap!=scope.ap)):
        raise ValueError("AP detail receipt scope changed")
    ctx=offline_context("show ap debug client-table")
    rows=client_table(clients.reply,context=ctx)
    samples, projection_ok=projection(rows,binding,key)
    keyed=set((r["client_mac"],r["bssid"]) for r in rows)
    complete=(expected_clients is not None and keyed==set(expected_clients)
              and len(keyed)==len(rows) and projection_ok and ctx.diagnostics.dropped_row_count==0)
    # No claim of a full survey from a parser footer or an empty list.
    scan_complete=False
    neighbors,inventory=(),frozenset()
    if rf is not None and _matches(scope,monitor,"monitor_ap_list"):
        try:
            parsed=monitor_ap_list(monitor.reply,scope.name)
            neighbors,inventory=monitor_rows(parsed["rows"],rf,key,managed,
                                              seen_times=seen_times if seen_times is not None else {})
            # A provider must supply the complete scan envelope independently.
            scan_complete=(seen_times is not None and scan_channel is not None and type(scan_at) is int
                           and 0<=scan_at<=monitor.received_at and parsed["reported_count_matched"])
        except (ParseError, TypeError, ValueError):
            pass
    return Packet(clients.received_at,samples if complete else (),rf,neighbors,scan_complete,
                  inventory,inventory_coverage,
                  scan_at if scan_complete else None,
                  scan_channel,clients_complete=complete)
