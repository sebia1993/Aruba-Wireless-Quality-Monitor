"""Verification-reference ONLY: actual packaged Service B/C on a fresh hosted VM.

No AWQM SCM registration, Service start, operating SSH, production data, or
release artifact. Each B/C job gets a separate disposable machine.
"""
from contextlib import closing
from dataclasses import dataclass,field
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys

from awqm.data_reset import Mode
from awqm.service_config import load_config
from awqm.service_reset_admission import Operation,_native_service_root
from awqm.service_reset_host_backend import review_host_admin_service_transaction
from awqm.service_reset_custody import _acl_proof
from tools.hosted_admin_inno_validation import (probe_selector,registration_exists,
    require_absent_service,require,_fixture_digest)
from awqm.windows_uninstall_transport import read_registered_service_member
from tools.hosted_scm_validation import provision_account
from tools.hosted_service_reset_seal import set_fixture_acl

_CONFIG="config/service.json"
_CREDENTIAL="secrets/fixture.dpapi"
_KNOWN="secrets/known_hosts"
_AGGREGATE="data/radio_5m_202612.db"
_MIXED="devices.sqlite3"
_UNKNOWN="fixture-unclassified-preserve.txt"
_SITE="hosted-bc-verification"
_REF="refs/heads/verify/awqm-service-inno-bc"
_JOB="service-bc-verify"


def require_qualification_host():
    if (sys.platform!="win32" or not ctypes.windll.shell32.IsUserAnAdmin()
            or os.environ.get("GITHUB_ACTIONS")!="true"
            or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted"
            or os.environ.get("GITHUB_REF")!=_REF
            or os.environ.get("GITHUB_JOB")!=_JOB):
        raise RuntimeError("Positive Service verification outside the exact disposable ref/job")


@dataclass(frozen=True,slots=True,repr=False)
class QualificationFixture:
    root: Path=field(repr=False)
    service_sid: str=field(repr=False)
    account: str=field(repr=False)
    root_identity: tuple=field(repr=False)
    administrator_sid: str=field(repr=False)
    records: dict=field(repr=False)
    acl_proofs: dict=field(repr=False)
    target_counts: dict
    external: Path=field(repr=False)
    external_digest: str=field(repr=False)

    def _scope(self):
        require_qualification_host()
        require_absent_service()
        require(self.root==_native_service_root() and self.root.resolve(strict=True)==self.root
                and re.fullmatch(r"AwqmBc[0-9a-f]{12}",self.account),
                "Verification Service fixture scope changed")
        require(self.external.is_file() and _fixture_digest(self.external)==self.external_digest,
                "Unrelated fixture file changed")
        require(not (self.root/".awqm-reset-pending.json").exists(),"Reset not terminal")

    def assert_before(self):
        self._scope()
        require(not any(self.root.glob(".awqm-reset-service-*")),"Synthetic fixture already has Service recovery evidence")
        cfg=load_config(self.root)
        require(cfg.account==".\\"+self.account and cfg.site==_SITE,"Synthetic configured account changed")
        require(all((self.root/name).is_file() and _fixture_digest(self.root/name)==digest
                    and _acl_proof(self.root/name,self.service_sid)==self.acl_proofs[name]
                    for name,digest in self.records.items()),"Synthetic protected data before-state changed")

    def assert_after(self,choice):
        self._scope()
        require(choice in ("B","C"),"Unknown synthetic choice")
        purge=(_AGGREGATE,) if choice=="B" else (_CONFIG,_KNOWN,_CREDENTIAL,_AGGREGATE,_MIXED)
        require(all(not (self.root/name).exists() for name in purge),"Service owned deletion result incomplete")
        retained=(_CONFIG,_KNOWN,_CREDENTIAL,_UNKNOWN) if choice=="B" else (_UNKNOWN,)
        require(all((self.root/name).is_file() and _fixture_digest(self.root/name)==self.records[name]
                    and _acl_proof(self.root/name,self.service_sid)==self.acl_proofs[name]
                    for name in retained),"Service preserved data/ACL changed")
        if choice=="B":
            with closing(sqlite3.connect((self.root/_MIXED).as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
                require(db.execute("SELECT count(*) FROM management_area_windows").fetchone()==(0,),
                        "Service mixed observation history not scrubbed")
                require(db.execute("SELECT value FROM retained_config WHERE key='fixture'").fetchone()==("keep",),
                        "Service mixed retained record lost")
            require(_acl_proof(self.root/_MIXED,self.service_sid)==self.acl_proofs[_MIXED],
                    "Service mixed DB exact ACL changed")
        closeouts=tuple(self.root.glob(".awqm-reset-service-closeout-*"))
        require(len(closeouts)==1 and closeouts[0].is_file(),"Service protected terminal evidence not retained")
        from awqm.windows_security import _hold_windows_reset_evidence
        from awqm.service_reset_cleanup import _decode_closeout
        match=re.fullmatch(r"\.awqm-reset-service-closeout-([0-9a-f]{32})",closeouts[0].name)
        require(match is not None,"Unrecognized retained Service closeout")
        with _hold_windows_reset_evidence(self.root,closeouts[0].name,self.root_identity,
            self.administrator_sid) as raw:
            closeout=_decode_closeout(raw,self.root,self.root_identity,self.administrator_sid,
                match[1],"AWQM","commit")
            proof=closeout.terminal.manifest.prepared.proof
            require(proof.seal.service_sid==self.service_sid
                and proof.seal.registration.state=="missing"
                and proof.seal.operation==Operation.UNINSTALL.value
                and proof.intent.mode is (Mode.HISTORY if choice=="B" else Mode.FULL)
                and proof.intent.backup is False and closeout.terminal.disposition=="commit",
                "Retained Service terminal proof differs from exact synthetic choice")


def seed_fixture(root,account,sid):
    from awqm.storage import AGG_SCHEMA,AGG_COLUMNS
    require_qualification_host()
    require(root==_native_service_root() and not root.exists(),"Fresh fixed Service data scope required")
    root.mkdir()
    set_fixture_acl(root,sid,container=True)
    for directory in ("config","secrets","data","backup","logs"):
        path=root/directory;path.mkdir();set_fixture_acl(path,sid,container=True)
    (root/_CONFIG).write_text(json.dumps({"version":1,"mode":"diagnostic","authorized":True,
        "windows_account":".\\"+account,"site":_SITE,"known_hosts":_KNOWN,
        "controllers":[{"id":"fixture","ip":"192.0.2.10","username":"fixture-only","credential":_CREDENTIAL}]}),
        encoding="utf-8")
    (root/_KNOWN).write_bytes(b"synthetic known hosts, never used")
    (root/_CREDENTIAL).write_bytes(b"synthetic placeholder, never decrypted or used")
    (root/_UNKNOWN).write_bytes(b"unclassified preservation fixture")
    with closing(sqlite3.connect(root/_AGGREGATE)) as db:
        db.execute(AGG_SCHEMA)
        row=(1797000000,"fixture-radio",1,"5GHz",44,"aos8-cli-unvalidated",
             1,1,0,40.0,40.0,40.0,2.0,2.0,2.0,-96.0,-96.0,-96.0,3)
        db.execute("INSERT INTO radio_aggregate VALUES("+",".join("?" for _ in AGG_COLUMNS)+")",row)
        db.commit()
    with closing(sqlite3.connect(root/_MIXED)) as db:
        db.executescript("CREATE TABLE management_area_windows(area,slot,host,lo,hi);"
                         "INSERT INTO management_area_windows VALUES('fixture','one','synthetic',1,2);"
                         "CREATE TABLE retained_config(key,value);"
                         "INSERT INTO retained_config VALUES('fixture','keep');")
        db.commit()
    names=(_CONFIG,_KNOWN,_CREDENTIAL,_AGGREGATE,_MIXED,_UNKNOWN)
    for name in names:set_fixture_acl(root/name,sid,container=False)
    # Actual source-side admission, not a mocked proof. Both modes must
    # have exact real SCM absence and native ACL/content custody.
    expected={"B":(((_AGGREGATE,),(_MIXED,)),Mode.HISTORY),
              "C":((tuple(sorted((_CONFIG,_KNOWN,_CREDENTIAL,_AGGREGATE,_MIXED))),()),Mode.FULL)}
    counts={}
    for choice,(targets,mode) in expected.items():
        proof=review_host_admin_service_transaction(Operation.UNINSTALL,mode,authorized=lambda:True)
        require(proof.plan.root==root and proof.seal.service_sid==sid and proof.seal.registration.state=="missing"
                and tuple(sorted(proof.plan.purge_files))==targets[0]
                and tuple(sorted(proof.plan.mixed_databases))==targets[1],"Fixture exact native plan mismatch")
        counts[choice]=(len(proof.plan.purge_files),len(proof.plan.mixed_databases))
    external=root.parent/("AWQM-BC-synthetic-outside-"+secrets.token_hex(16)+".txt")
    with external.open("xb") as stream:stream.write(b"outside exact synthetic preservation")
    fixture=QualificationFixture(root,sid,account,proof.intent.root_identity,proof.seal.administrator_sid,
        {name:_fixture_digest(root/name) for name in names},
        {name:_acl_proof(root/name,sid) for name in names},counts,external,_fixture_digest(external))
    fixture.assert_before()
    return fixture


def main():
    require_qualification_host()
    if len(sys.argv)!=4 or sys.argv[3] not in ("B","C"):raise RuntimeError("Expected verification installer, evidence path and exact B/C")
    installer=Path(sys.argv[1]).resolve(strict=True);output=Path(sys.argv[2]);choice=sys.argv[3]
    require(installer.name=="AWQM.exe","Exact verification-only candidate EXE required")
    from win32com.shell import shell,shellcon
    import win32net
    program=Path(shell.SHGetFolderPath(0,shellcon.CSIDL_PROGRAM_FILES,0,0))
    app=program/"AWQM"/"AWQM.exe";root=_native_service_root()
    require_absent_service()
    require(not registration_exists() and not any(path.exists() for path in (app.parent,program/"AWQM Setup",root)),
            "Pre-existing machine AWQM program/data; no fixture mutation")
    result=subprocess.run([str(installer),"/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART","/ALLUSERS"],timeout=120)
    require(result.returncode==0 and app.is_file() and registration_exists(),"Candidate machine installation failed")
    _,registered,program_scope=read_registered_service_member()
    uninstaller=Path(registered)
    require(Path(program_scope)==program and uninstaller.is_file(),"Exact machine registration unavailable")
    account="AwqmBc"+secrets.token_hex(6)
    password="Aa9!"+secrets.token_urlsafe(28)
    sid=provision_account(account,password,service_logon=False)
    del password
    try:
        fixture=seed_fixture(root,account,sid)
        direct=subprocess.run([str(app),"--internal-service-uninstall-review"],timeout=20)
        require(direct.returncode==13,"Direct verification helper outside live Inno chain admitted")
        fixture.assert_before()
        cancelled=probe_selector(uninstaller,app,affirm_a=False,data_choice=choice,affirm_data=False,fixture=fixture)
        fixture.assert_before()
        accepted=probe_selector(uninstaller,app,affirm_a=False,data_choice=choice,affirm_data=True,fixture=fixture)
        fixture.assert_after(choice)
        require(not registration_exists() and not app.exists(),"Program/HKLM removal unverified")
        result={"qualification_only":True,"not_product_release":True,"source_ref":_REF,
                "source_sha":os.environ.get("GITHUB_SHA"),"installer_sha256":hashlib.sha256(installer.read_bytes()).hexdigest(),
                "mode":choice,"direct_invocation_blocked":True,"synthetic_account":True,"scm_absent":True,
                "protected_files":True,"cancellation":cancelled,"affirmative":accepted}
        output.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
        print(json.dumps(result,sort_keys=True),flush=True)
    finally:
        # Only the unique fixture identity. The ephemeral machine itself
        # is discarded; never recursively delete residue or an unexpected path.
        win32net.NetUserDel(None,account)


if __name__=="__main__":
    # The exact fixture class is imported by the separate native UI harness.
    # Avoid a second module identity when launched with python -m.
    sys.modules.setdefault("tools.hosted_service_inno_bc",sys.modules[__name__])
    main()
