"""Local desktop scope for an AP detail provider; no central API, no commands."""
from dataclasses import dataclass

from .ap_detail_evidence import AP
from .operations_queries import query_fields, target_id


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
        self._cycle.close()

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
