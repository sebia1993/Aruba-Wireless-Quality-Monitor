"""The optional §0 mapping accepts only literal, attested observations on its own endpoint."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from awqm.cli_command_keys import ROLE_PROBE
from awqm.collector import command
from awqm.hang_role_scope import literal_hash, load_field_role_probe
from awqm.hang_roles import MD, MM, UNKNOWN, RoleGate, RoleHeld
from tests.test_hang_roles import IP, KEY, OTHER, SLOT


class _Session:
    host_key_fingerprint = KEY
    prompt_mode = "#"

    def __init__(self):
        self.calls = []
        self.account = "labuser"
        handshake = SimpleNamespace(remote_version="SSH-2.0-fixture 8.10.0.99",is_authenticated=lambda:True,
                                    get_username=lambda:self.account)
        self.transport=SimpleNamespace(client=SimpleNamespace(get_transport=lambda:handshake))
        self.responses = {"show roleinfo":"synthetic self mode"}
        self.prompt_status = "matched"

    def run_response(self,name,target,**kwargs):
        assert target is ROLE_PROBE
        self.calls.append(name)
        text = self.responses[name]
        return SimpleNamespace(text=text,evidence=SimpleNamespace(
            command_key=name,source="ssh",sequence=len(self.calls),received_bytes=len(text),
            prompt_status=self.prompt_status,echo_status="matched"))


class SiteScope(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        (self.root / "config").mkdir()
        self.row=dict(ip=IP,fingerprint=KEY,approved_build="8.10.0.99",account="labuser",
                      ssh_banner="SSH-2.0-fixture 8.10.0.99",prompt_mode="#",roleinfo={literal_hash("synthetic self mode"):MD},
                      switches=dict(header="endpoint status",ip_column=0,
                          self_rows={literal_hash(IP+" self-fixture"):MM}))
        self.session=_Session()

    def load(self, fallback=False):
        path=self.root / "config" / "hang-role-scope.json"
        path.write_text(json.dumps({"version":1,"nodes":[self.row]}),encoding="utf-8")
        return load_field_role_probe(self.root,allow_fallback=fallback)

    def test_require_approved_key_account_context_prompt_and_complete_response(self):
        probe=self.load()
        self.assertEqual(probe(self.session,IP),(MD,"verified"))
        self.session.account="different"
        self.assertEqual(probe(self.session,IP)[0],UNKNOWN)
        self.assertEqual(self.session.calls,["show roleinfo"])
        self.session.account="labuser"
        self.session.prompt_mode=">"
        self.assertEqual(probe(self.session,IP)[0],UNKNOWN)
        self.session.prompt_mode="#"
        self.session.prompt_status="lost"
        self.assertEqual(probe(self.session,IP),(UNKNOWN,"incomplete"))
        self.session.prompt_status="matched"
        self.session.responses["show roleinfo"] += "\nother role"
        self.assertEqual(probe(self.session,IP),(UNKNOWN,"unmapped"))
        gate=RoleGate(self.root/"r.db",trusted_keys=lambda *_:(OTHER,),probe=probe)
        with self.assertRaises(RoleHeld) as ex:
            gate.prepare(SLOT,IP)
        self.assertEqual(ex.exception.reason,"mapping_unavailable")

    def test_fallback_on_denial_only_and_single_own_row(self):
        self.session.responses["show roleinfo"]="permission denied"
        self.session.responses["show switches"]="endpoint status\n192.0.2.90 child\n"+IP+" self-fixture"
        self.assertEqual(self.load()(self.session,IP),(UNKNOWN,"permission_denied"))
        self.assertEqual(self.session.calls,["show roleinfo"])
        probe=self.load(True)
        self.assertEqual(probe(self.session,IP),(MM,"verified"))
        self.session.responses["show switches"]+="\n"+IP+" duplicate"
        self.assertEqual(probe(self.session,IP),(UNKNOWN,"conflict"))
        self.session.responses["show switches"]="endpoint status\n192.0.2.90 child"
        self.assertEqual(probe(self.session,IP),(UNKNOWN,"conflict"))
        self.session.responses["show roleinfo"]="an unfamiliar role"
        self.session.calls.clear()
        self.assertEqual(probe(self.session,IP),(UNKNOWN,"unmapped"))
        self.assertEqual(self.session.calls,["show roleinfo"])

    def test_role_commands_require_private_capability(self):
        for name in ("show roleinfo","show switches"):
            with self.assertRaises(ValueError):
                command(name)
            with self.assertRaises(ValueError):
                command(name,"role_probe")
            self.assertEqual(command(name,ROLE_PROBE),name)

