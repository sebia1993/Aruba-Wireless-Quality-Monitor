"""Synthetic offline host key enrollment, rotation and revocation."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import paramiko

from awqm.device_profiles import DeviceProfile, Profiles
from awqm.hang_trust import approved_key, approve_service_key


def public(key):
    return key.get_name() + " " + key.get_base64()


class OfflineTrust(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = paramiko.RSAKey.generate(2048)
        cls.new = paramiko.RSAKey.generate(2048)

    def test_only_independently_matching_single_public_key_is_accepted(self):
        self.assertEqual(approved_key(public(self.old),self.old.fingerprint).asbytes(),self.old.asbytes())
        for entry,expected in ((public(self.old),self.new.fingerprint),
                               (public(self.old)+"\n"+public(self.new),self.new.fingerprint),
                               ("ssh-rsa ***",self.old.fingerprint)):
            with self.subTest(), self.assertRaises(ValueError):
                approved_key(entry,expected)

    def test_registered_desktop_target_only_preserves_dedicated_and_saved_credentials(self):
        with TemporaryDirectory() as temp,patch.object(Path,"home",return_value=Path(temp)), \
                patch("awqm.dpapi.protect",side_effect=lambda v:b"fixture:"+v), \
                patch("awqm.dpapi.unprotect",side_effect=lambda v:v.removeprefix(b"fixture:")):
            store=Profiles(Path(temp)/"desktop")
            p=DeviceProfile("WLC-1","192.0.2.1","tester",fingerprint=self.old.fingerprint)
            peer=DeviceProfile("WLC-2","192.0.2.2","tester")
            store.save(p,"temporary",True)
            store.save(peer,"peer",False)
            candidate,rev=store.exception_candidate(p,"other","override")
            store.save_verified_exception(p,candidate,"override",True,rev)
            with self.assertRaises(ValueError):
                store.approve_role_key(p,public(self.old),self.new.fingerprint)
            self.assertEqual(store.trusted_role_keys(p.id,p.host),(self.old.fingerprint,))
            store.approve_role_key(p,public(self.new),self.new.fingerprint)
            updated=replace(p,fingerprint=self.new.fingerprint)
            self.assertEqual(store.trusted_role_keys(updated.id,updated.host),(self.new.fingerprint,))
            self.assertEqual(store.account_override(updated)[1],"override")
            self.assertEqual(store.password(updated),"temporary")
            self.assertEqual(store.password(peer),"peer")
            self.assertEqual(store.trusted_role_keys(peer.id,peer.host),())
            with self.assertRaises(ValueError):
                store.approve_role_key(p,public(self.old),self.old.fingerprint)
            store.approve_role_key(peer,public(self.old),self.old.fingerprint)
            self.assertEqual(store.trusted_role_keys(peer.id,peer.host),(self.old.fingerprint,))

    def test_service_changes_one_literal_target_and_preserves_revocation_and_shared_rules(self):
        with TemporaryDirectory() as temp:
            path=Path(temp)/"known_hosts"
            ip="192.0.2.1"
            peer="192.0.2.2 "+public(self.old)+"\n"
            path.write_bytes(("# fixture\n"+peer+ip+" "+public(self.old)+"\n").encode())
            approve_service_key(path,ip,public(self.new),self.new.fingerprint)
            self.assertEqual(path.read_bytes(),("# fixture\n"+peer+ip+" "+public(self.new)+"\n").encode())
            for rules in ("@revoked "+ip+" "+public(self.new)+"\n","192.0.2.* "+public(self.old)+"\n"):
                before=(peer+rules).encode()
                path.write_bytes(before)
                with self.assertRaises(ValueError):
                    approve_service_key(path,ip,public(self.new),self.new.fingerprint)
                self.assertEqual(path.read_bytes(),before)
