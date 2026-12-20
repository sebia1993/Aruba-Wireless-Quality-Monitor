"""Local desktop scope for an AP detail provider; no central API, no commands."""
from dataclasses import dataclass
from threading import RLock
from time import monotonic
from re import fullmatch

from .ap_client_usage import client_usage

from .ap_detail_evidence import AP
from .operations_queries import query_fields, target_id
from .observation_scope import AP_CLIENT_USAGE as USAGE, AP_CLIENT_USAGE_ROUTES as USAGE_ROUTES


READ = "/api/ap-detail-evidence"
DESIGNATE = READ + "/designate"
CANCEL = READ + "/cancel"


@dataclass(frozen=True)
class Target:
    ap: AP
    controller: str
    radio_ids: frozenset[str]


class LocalAPDetailHost:
    """The resolver must revalidate physical ownership for every operation."""
    def __init__(self, resolve_current, cycle):
        self._resolve=resolve_current
        self._cycle=cycle
        self._usage={}
        self._usage_discarded={}
        self._usage_lock=RLock()

    def active_receipt(self, token):
        binding=self._resolve(token)
        return binding if type(binding) is Target and self._cycle.can_access(binding.ap,binding.controller) else None

    def designate_bound(self, binding):
        """Accept only the connection and physical scope captured by the caller."""
        try:
            generation=self._cycle.designate(binding.ap,binding.controller,"manual")
        except PermissionError:
            return 403,{"error":"ap_detail_not_approved"}
        except RuntimeError:
            return 409,{"error":"ap_detail_capacity_reached"}
        return 202,{"phase":"waiting","generation":generation}

    def is_current(self, token, binding, generation):
        current=self.active_receipt(token)
        return bool(current and current.ap==binding.ap and current.controller==binding.controller
                    and self._cycle.current(binding.ap,binding.controller,generation))

    def finish_bound(self, binding, generation):
        """End only the lease recorded by this host; any newer job stays running."""
        final=None
        data=self._cycle.view(binding.ap,300,controller=binding.controller)
        if data.get("generation")==generation and data.get("phase") in {"measured","partial"}:
            final=(data.get("traffic") or {}).get("simultaneous")
        self._cycle.cancel(binding.ap,generation=generation,controller=binding.controller)
        return final

    def policy_view(self):
        return self._cycle.policy_view()

    def tick(self):
        self._cycle.tick()

    def close(self):
        # Cycle policy can revoke access from inside the cycle lock.
        self._cycle.close()
        self._usage.clear()
        self._usage_discarded.clear()

    def usage(self, path, fields, owner, *, allowed=None, scope_key=None):
        if not owner:
            return 403,{"error":"ap_detail_not_approved"}
        if path.path==USAGE and fields is None:
            query=query_fields(path,{"id","view"})
        elif path.path in USAGE_ROUTES-{USAGE} and type(fields) is dict and not path.query and fields.keys()=={"id","view"}:
            query=fields
        else:
            raise ValueError("invalid AP usage operation")
        token=target_id(query["id"])
        tab=query["view"]
        if not isinstance(tab,str) or not fullmatch(r"[0-9a-f]{32}",tab):
            raise ValueError("invalid AP usage view")
        viewkey=(owner,tab)
        lease_owner=f"{owner}:{tab}"
        with self._usage_lock:
            now=monotonic()
            for key, item in tuple(self._usage.items()):
                if item["expires"]+30<=now:
                    self._usage.pop(key,None)
            for key, expiry in tuple(self._usage_discarded.items()):
                if expiry<=now:
                    self._usage_discarded.pop(key,None)
            lease=self._usage.get(viewkey)
            if lease and (lease["token"],lease["scope_key"])!=(token,scope_key):
                return 404,{"error":"ap_detail_scope_unavailable"}
            binding=self.active_receipt(token)
            permitted = binding and (allowed is None or binding.controller in allowed)
            if not permitted or (lease and lease["binding"]!=binding):
                if lease and lease["token"]==token:
                    prior=lease["binding"]
                    if lease["owned"]:
                        self._cycle.cancel_usage(prior.ap,prior.controller,lease["generation"],lease_owner)
                    self._usage.pop(viewkey,None)
                return 404,{"error":"ap_detail_scope_unavailable"}
            action=path.path
            stamp=(viewkey,token,scope_key)
            if action==USAGE+"/discard":
                # A browser can close while its POST is still in flight. Record
                # the closure even when discard reached the host before start.
                self._usage_discarded[stamp]=now+300
                while len(self._usage_discarded)>128:
                    self._usage_discarded.pop(next(iter(self._usage_discarded)),None)
                if lease and lease["owned"]:
                    self._cycle.cancel_usage(binding.ap,binding.controller,lease["generation"],lease_owner)
                self._usage.pop(viewkey,None)
                return 200,{"status":"discarded"}
            if action==USAGE+"/start" and stamp in self._usage_discarded:
                return 409,{"error":"ap_usage_discarded"}
            if action==USAGE+"/start" and lease is None:
                if len(self._usage)>=16:
                    return 409,{"error":"ap_detail_capacity_reached"}
                try:
                    generation,owned,start,until=self._cycle.designate_usage(binding.ap,binding.controller,lease_owner,receipt=True)
                except PermissionError:
                    return 403,{"error":"ap_detail_not_approved"}
                except RuntimeError:
                    return 409,{"error":"ap_detail_capacity_reached"}
                lease=dict(binding=binding,token=token,scope_key=scope_key,generation=generation,owned=owned,start=start,
                           until=until,expires=now+300,labels={},final=None)
                self._usage[viewkey]=lease
            if lease is None and action==USAGE and len(self._usage)<16:
                if (existing:=self._cycle.reuse_usage(binding.ap,binding.controller,lease_owner)) is not None:
                    generation,start,until=existing
                    lease=dict(binding=binding,token=token,scope_key=scope_key,generation=generation,owned=False,start=start,
                               until=until,expires=now+300,labels={},final=None)
                    self._usage[viewkey]=lease
            if lease is None:
                return ((200,{"status":"idle"}) if action==USAGE else
                        (404,{"error":"ap_usage_not_started"}))
            if lease["final"] is not None:
                return 200,lease["final"]
            sample=self._cycle.read_usage(binding.ap,binding.controller,lease["generation"],lease_owner,
                                          lease["start"],lease["until"])
            if self.active_receipt(token)!=binding:
                return 403,{"error":"ap_detail_scope_changed"}
            public=client_usage((sample or {}).get("evidence",{}),lease["labels"],(sample or {}).get("roster"))
            stopped=action==USAGE+"/stop"
            ended=stopped or not sample or sample.get("ended") or now>=lease["expires"]
            public.update(owned=lease["owned"],first_at=(sample or {}).get("first_at"),status=(sample or {}).get("status","unavailable"),
                          last_at=(sample or {}).get("last_at"), ended=bool(ended),
                          remaining_seconds=max(0,int(lease["expires"]-now)) if not ended else 0)
            if sample and public["status"]=="measured":
                lease["last_valid"]=dict(public)
            if ended:
                if not public["rows"] and sample and lease.get("last_valid"):
                    public={**lease["last_valid"],"ended":True,"remaining_seconds":0}
                if lease["owned"]:
                    self._cycle.cancel_usage(binding.ap,binding.controller,lease["generation"],lease_owner)
                lease["labels"].clear()
                lease["final"]=public
            return 200,public

    def dispatch(self, path, fields):
        if fields is None and path.path==READ:
            q=query_fields(path,{"id","window"},("radio",))
            if q["window"] not in {"60","300"}:
                raise ValueError("unsupported AP window")
            radio=target_id(q["radio"]) if "radio" in q else None
        elif type(fields) is dict and not path.query and (
            (path.path==DESIGNATE and fields.keys()=={"id"})
            or (path.path==CANCEL and fields.keys()=={"id","generation"})
        ):
            q,radio=fields,None
        else:
            raise ValueError("invalid AP detail operation")
        token=target_id(q["id"])
        binding=self._resolve(token)
        if type(binding) is not Target or (radio is not None and radio not in binding.radio_ids):
            return 404,{"error":"ap_detail_scope_unavailable"}
        if not self._cycle.can_access(binding.ap,binding.controller):
            return 403,{"error":"ap_detail_not_approved"}
        if path.path==READ:
            data=self._cycle.view(binding.ap,int(q["window"]),radio,controller=binding.controller)
            if data["phase"]=="not_permitted" or self._resolve(token)!=binding:
                return 403,{"error":"ap_detail_scope_changed"}
            return 200,{"enabled":True,**data}
        if path.path==DESIGNATE:
            return self.designate_bound(binding)
        raw=q["generation"]
        if not isinstance(raw,str) or not raw.isascii() or not raw.isdigit() or not 1<=len(raw)<=15:
            raise ValueError("invalid AP detail generation")
        cancelled=self._cycle.cancel(binding.ap,generation=int(raw),controller=binding.controller)
        return (200,{"phase":"before_detail"}) if cancelled else (409,{"error":"ap_detail_generation_changed"})
