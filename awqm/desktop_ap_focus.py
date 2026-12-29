"""Join the desktop's current physical AP publication to its owning SSH slot."""
from dataclasses import dataclass
import secrets

from .ap_detail_cycle import DetailCycle
from .ap_detail_evidence import AP
from .ap_detail_host import LocalAPDetailHost, Target
from .ap_detail_receipts import ReadScope
from .ap_detail_target import binding_from_physical_id, current_ap_binding
from .desktop_ap_policy import load_policy
from .desktop_ap_receipts import DesktopReceipts
from .desktop_ap_transport import read_focus


@dataclass(frozen=True)
class _Selection:
    scope: ReadScope
    radios: dict

    def target(self):
        return Target(self.scope.ap, self.scope.controller, frozenset(self.radios.values()))


class DesktopAPFocus(LocalAPDetailHost):
    def __init__(self, cfg, policy, engine, view, profiles, proof, enabled):
        self.cfg, self.policy = cfg, policy
        self.engine, self.view = engine, view
        self.profiles, self.proof, self.enabled = profiles, proof, enabled
        self.mapper = DesktopReceipts(secrets.token_bytes(32))
        self._anchors = {}
        self._revision = None
        cycle = DetailCycle(policy.poll, None, lambda: int(view.clock()), permitted=self._permitted)
        super().__init__(self._target, cycle)

    def _publication(self, token):
        view = self.view
        with view.lock:
            if self._revision != view.publication_revision:
                self._anchors = {view.token("obs-ap\0" + physical): radio
                                 for radio, physical in view.ap_index.items()}
                self._revision = view.publication_revision
            anchor = self._anchors.get(token)
            if not anchor:
                return None
            page = view.page(ap_radio_token=anchor)
            if not page["available"] or page["total"] != len(page["rows"]):
                return None
            rows = [r for r in page["rows"] if r["display_fresh"] and r["freshness"] == "observed"]
            if not rows or len({(r["controller"],r["ap_name"]) for r in rows}) != 1:
                return None
            return binding_from_physical_id(view.ap_index[anchor]), rows

    def _selection(self, token):
        try:
            publication = self._publication(token)
            if not publication:
                return None
            binding, rows = publication
            controller, name = rows[0]["controller"], rows[0]["ap_name"]
            if not self.enabled(controller):
                return None
            worker = self.engine.workers.get(controller)
            if worker is None:
                return None
            now = int(worker.wall())
            generation = worker.generation
            shell = worker.session
            registered = [p for p in self.profiles() if p.id == controller]
            expected = [(t.ip,t.username) for t in self.cfg.targets if t.id == controller]
            if load_policy(self.cfg,now) != self.policy:
                # A restored file must never resume an observed revocation.
                self.close()
                return None
            if len(registered) != 1 or [(registered[0].host,registered[0].username)] != expected:
                self.disconnect(controller)
                return None
            pin = None
            if self.policy.grants is None:
                profile = registered[0]
                pin = self.proof(controller, profile.host)
                if not pin or (profile.fingerprint and profile.fingerprint != pin):
                    self.disconnect(controller)
                    return None
            if (not shell or shell.stopped is None or shell.stopped.is_set()
                    or not self.policy.permits(worker,now,pinned_key=pin) or current_ap_binding(worker,name,now) != binding):
                return None
            reading = worker.latest["show ap radio-summary"]
            active = next(a for a in worker.latest["show ap active details"].data if a["name"] == name)
            service = [(r["band"],r["channel"]) for r in reading.data
                       if r["name"] == name and r["ip"] == active["ip"] and r["service"]]
            radios = {(r["band"],r["channel"]):r["id"] for r in rows}
            if (len(radios) != len(rows) or len(service) != len(radios) or set(service) != set(radios)
                    or any(r["observed_at"] != reading.observed_at for r in rows)
                    or worker.generation != generation or worker.session is not shell or not self.enabled(controller)):
                return None
            connection = f"{worker.instance_id}:{generation}"
            # No previous connection can resume a designation, even for the same wired AP.
            ap = AP(self.view.token("focus-slot\0"+connection),token)
            return _Selection(ReadScope(ap,name,controller,connection,binding),radios)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, StopIteration):
            return None

    def _target(self, token):
        selected = self._selection(token)
        return selected.target() if selected else None

    def _permitted(self, ap, controller):
        target = self._target(ap.physical_id)
        return bool(target and target.ap == ap and target.controller == controller)

    def tick(self):
        """A web or timer call never borrows the slot."""

    def disconnect(self, controller):
        self._cycle.disconnect(controller)

    def collect(self, worker, shell):
        lost = False

        def read(ap, controller, generation):
            nonlocal lost
            selected = self._selection(ap.physical_id)
            if not selected or selected.scope.ap != ap or selected.scope.controller != controller:
                raise PermissionError("focus target changed")

            def valid():
                return (not lost and worker.session is shell and not shell.stopped.is_set()
                        and self._cycle.current(ap,controller,generation)
                        and self._selection(ap.physical_id) == selected)

            try:
                return read_focus(worker, shell, selected.scope, valid=valid, deadline=shell.deadline,
                                  mapper=self.mapper, direction=self.policy.direction or "aos8_ap",
                                  radio_ids=selected.radios,
                                  probe_version=self.policy.grants is None)
            except ConnectionError:
                lost = True
                raise

        # A periodic supplemental version check can finish just after the base
        # radio poll. Wait for the next R01 without using the older observation.
        version = worker.latest.get("show version")
        radio = worker.latest.get("show ap radio-summary")
        if (self.policy.grants is not None and version and radio and version.generation == worker.generation
                and worker.outcomes.get(version.command) is version
                and version.observed_at > radio.observed_at):
            return False
        self._cycle.tick(controller=worker.controller, slot_reader=read)
        return lost
