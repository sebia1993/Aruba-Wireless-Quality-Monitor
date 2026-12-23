"""Private sealed Service registration evidence; never an execution receipt.

This seal revalidates SCM without loading the Service configuration that a
future FULL reset may remove. It cannot grant reset, uninstall, or recovery.
A separate durable custody manifest and native transaction is still required.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import tempfile

from .data_reset import StalePlan
from .service_reset_admission import Operation
from .service_reset_custody import ServiceScopeCustody
from .uninstall_scope import _unique_fields

_NAME = re.compile(r"AWQM(?:ResetProof[0-9a-f]{16})?\Z")
_SID = re.compile(r"S-1-(?:[0-9]{1,14}-){1,14}[0-9]{1,10}\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[0-9a-f]{32}\Z")
_LIMIT = 4096


def _canonical(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                       allow_nan=False)+"\n").encode("ascii")


def _identity(obj):
    if (type(obj) not in (tuple,list) or len(obj)!=2
            or any(type(v) is not int for v in obj)
            or not 0 <= obj[0] < 2**32 or not 0 < obj[1] < 2**64):
        raise StalePlan("invalid Service receipt identity")
    return tuple(obj)


def _valid_text(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


@dataclass(frozen=True, slots=True, repr=False)
class RegistrationProof:
    name: str
    sid: str = field(repr=False)
    state: str
    digest: str = field(repr=False)


def read_registration(name, installed, service_sid, *, expected_state):
    """Open an actual SCM object read-only; never start, stop or configure it.

    The only alternate name is a unique hosted-qualification fixture. No
    arbitrary Service name can enter the native observer.
    """
    from .windows_security import account_sid
    from .windows_update import require_admin
    from .winservice import registration_command
    import win32con
    import win32service as scm
    import win32security as security

    if (not _valid_text(name,_NAME) or not _valid_text(service_sid,_SID)
            or expected_state not in ("stopped","missing")):
        raise StalePlan("invalid Service registration admission")
    if name != "AWQM" and not all((os.environ.get("GITHUB_ACTIONS")=="true",
            os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
            os.environ.get("GITHUB_JOB")=="service-lifecycle")):
        raise StalePlan("disposable hosted qualification required")
    require_admin()
    manager = scm.OpenSCManager(None,None,scm.SC_MANAGER_CONNECT)
    handle = None
    try:
        try:
            handle = scm.OpenService(manager,name,
                scm.SERVICE_QUERY_STATUS|scm.SERVICE_QUERY_CONFIG|win32con.READ_CONTROL)
        except Exception as exc:
            if getattr(exc,"winerror",None)==1060 and expected_state=="missing":
                return RegistrationProof(name,service_sid,"missing",
                    sha256(_canonical({"name":name,"state":"missing"})).hexdigest())
            raise StalePlan("Service registration not verified") from None
        if expected_state != "stopped":
            raise StalePlan("Service registration still exists")

        def snapshot():
            status = scm.QueryServiceStatus(handle)
            config = scm.QueryServiceConfig(handle)
            if (status[1]!=scm.SERVICE_STOPPED or config[0]!=scm.SERVICE_WIN32_OWN_PROCESS
                    or config[1] not in (scm.SERVICE_AUTO_START,scm.SERVICE_DEMAND_START,scm.SERVICE_DISABLED)
                    or account_sid(config[7])!=service_sid):
                raise StalePlan("Service registration or account changed")
            registration_command(installed,config[3])
            flags = security.OWNER_SECURITY_INFORMATION|security.GROUP_SECURITY_INFORMATION|security.DACL_SECURITY_INFORMATION
            descriptor = security.GetSecurityInfo(handle,security.SE_SERVICE,flags)
            sddl = security.ConvertSecurityDescriptorToStringSecurityDescriptor(descriptor,1,flags)
            # Fingerprint raw configuration (including executable spelling,
            # dependencies, startup and error policy), service ACL and recovery.
            details = [scm.QueryServiceConfig2(handle,kind) for kind in (
                scm.SERVICE_CONFIG_DESCRIPTION,scm.SERVICE_CONFIG_FAILURE_ACTIONS,
                scm.SERVICE_CONFIG_FAILURE_ACTIONS_FLAG,scm.SERVICE_CONFIG_DELAYED_AUTO_START_INFO)]
            return sha256(_canonical({"name":name,"sid":service_sid,"config":config,
                          "acl":sddl,"details":details})).hexdigest()
        before=snapshot()
        if snapshot()!=before:
            raise StalePlan("Service registration changed during inspection")
        return RegistrationProof(name,service_sid,"stopped",before)
    except StalePlan:
        raise
    except Exception:
        raise StalePlan("Service registration could not be verified") from None
    finally:
        if handle is not None:
            scm.CloseServiceHandle(handle)
        scm.CloseServiceHandle(manager)


def _custody_payload(custody):
    def acl(value):
        if type(value) is not bytes or len(value)!=32:
            raise StalePlan("invalid Service custody ACL proof")
        return value.hex()
    dirs = [(name,_identity(ident),acl(proof)) for name,ident,proof in custody.directory_proofs]
    files=[]
    for name,parent,receipt,proof in custody.file_proofs:
        ident,size,modified,digest=receipt
        if (type(size) is not int or size<0 or not isinstance(modified,datetime)
                or modified.utcoffset() is None or not _valid_text(digest,_HEX)):
            raise StalePlan("invalid Service custody member proof")
        files.append((name,_identity(parent),_identity(ident),size,
                      modified.astimezone(timezone.utc).isoformat(timespec="microseconds"),digest,acl(proof)))
    if (not dirs or dirs[0][:2]!=("",custody.review.ntfs_identity)
            or len(files)!=len(custody.review.plan.identities)
            or tuple(row[0] for row in files)!=tuple(name for name,_ in custody.review.plan.identities)):
        raise StalePlan("incomplete Service custody proof")
    return {"directories":dirs,"files":files}


def _custody_digest(custody):
    return sha256(_canonical(_custody_payload(custody))).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class ServiceRegistrationSeal:
    intent_id: str
    operation: str
    mode: str
    root_identity: tuple = field(repr=False)
    administrator_sid: str = field(repr=False)
    service_sid: str = field(repr=False)
    plan_signature: str = field(repr=False)
    config_digest: str = field(repr=False)
    custody_digest: str = field(repr=False)
    registration: RegistrationProof = field(repr=False)

    def bytes(self):
        data=_canonical({"format":"awqm-service-registration-seal-1","scope":"service",
            "intent":self.intent_id,"operation":self.operation,"mode":self.mode,
            "root":self.root_identity,"administrator":self.administrator_sid,"service":self.service_sid,
            "plan":self.plan_signature,"config":self.config_digest,"custody":self.custody_digest,
            "registration":{"name":self.registration.name,"sid":self.registration.sid,
                            "state":self.registration.state,"digest":self.registration.digest}})
        if len(data)>_LIMIT:
            raise StalePlan("Service seal exceeds bound")
        return data

    def public(self):
        return {"scope":"service","registration_state":self.registration.state,"can_execute":False}


def decode_service_seal(raw, *, expected_id, expected_root, expected_admin):
    """Strict canonical readback; expected scope must be separately established."""
    try:
        if type(raw) is not bytes or not 0<len(raw)<=_LIMIT:
            raise ValueError()
        row=json.loads(raw.decode("ascii"),object_pairs_hook=_unique_fields)
        if (type(row) is not dict or row.keys()!={"format","scope","intent","operation","mode","root",
                "administrator","service","plan","config","custody","registration"}
                or row["format"]!="awqm-service-registration-seal-1" or row["scope"]!="service"
                or not _valid_text(row["intent"],_ID) or row["intent"]!=expected_id
                or _identity(row["root"])!=_identity(expected_root)
                or not _valid_text(row["administrator"],_SID) or row["administrator"]!=expected_admin
                or not _valid_text(row["service"],_SID) or row["service"]==row["administrator"]
                or row["operation"] not in ("service_reset","service_uninstall")
                or row["mode"] not in ("history","full")
                or not all(_valid_text(row[k],_HEX) for k in ("plan","config","custody"))):
            raise ValueError()
        reg=row["registration"]
        if (type(reg) is not dict or reg.keys()!={"name","sid","state","digest"}
                or not _valid_text(reg["name"],_NAME) or reg["sid"]!=row["service"]
                or reg["state"]!=("stopped" if row["operation"]=="service_reset" else "missing")
                or not _valid_text(reg["digest"],_HEX)):
            raise ValueError()
        result=ServiceRegistrationSeal(row["intent"],row["operation"],row["mode"],_identity(row["root"]),
            row["administrator"],row["service"],row["plan"],row["config"],row["custody"],RegistrationProof(**reg))
        if result.bytes()!=raw:
            raise ValueError()
        return result
    except Exception:
        raise StalePlan("Service seal invalid or foreign") from None


def make_service_seal(custody, registration, *, intent_id):
    if type(custody) is not ServiceScopeCustody or type(registration) is not RegistrationProof:
        raise StalePlan("Service seal missing proof")
    review=custody.review
    result=ServiceRegistrationSeal(intent_id,review.operation.value,review.plan.mode.value,
        review.ntfs_identity,review.administrator_sid,review.service_sid,review.plan.signature,
        review.configuration_binding.hex(),_custody_digest(custody),registration)
    return decode_service_seal(result.bytes(),expected_id=intent_id,expected_root=review.ntfs_identity,
                               expected_admin=review.administrator_sid)


def verify_service_registration(proof, installed, *, current_admin):
    """Recheck the immutable SCM receipt without reading deleted config."""
    if type(proof) is not ServiceRegistrationSeal:
        raise StalePlan("Service seal missing proof")
    decode_service_seal(proof.bytes(),expected_id=proof.intent_id,expected_root=proof.root_identity,
                        expected_admin=current_admin)
    observed=read_registration(proof.registration.name,installed,proof.service_sid,
                               expected_state=proof.registration.state)
    if observed!=proof.registration:
        raise StalePlan("Service registration changed since seal")
    return True


def _seal_leaf(proof):
    if type(proof) is not ServiceRegistrationSeal or not _valid_text(proof.intent_id,_ID):
        raise StalePlan("invalid Service seal intent")
    return ".awqm-reset-service-seal-"+proof.intent_id


def _require_native_seal_root(root, registration_name):
    root=Path(root)
    if registration_name=="AWQM":
        from .service_reset_admission import _native_service_root
        if root!=_native_service_root():
            raise StalePlan("Service seal root is not the known ProgramData scope")
        return
    # A disposable hosted fixture uses a separately named temp directory,
    # never the real ProgramData or installed Service scope.
    if (not _valid_text(registration_name,_NAME)
            or not all((os.environ.get("GITHUB_ACTIONS")=="true",
                os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
                os.environ.get("GITHUB_JOB")=="service-lifecycle"))
            or root.name!="AWQM"
            or root.parent.parent!=Path(tempfile.gettempdir()).resolve()
            or not root.parent.name.startswith("AWQMResetProof-"+registration_name[-16:]+"-")):
        raise StalePlan("Service seal fixture root not admitted")


def _write_native_seal(root, proof, *, authorized):
    """Private scope-checked caller primitive, shared with Desktop writer.

    This makes one private, non-overwriting proof file. It does not arm a
    transaction or create a startup fence. No application route exposes it.
    """
    from .windows_security import current_sid, _write_private_reset_evidence
    _require_native_seal_root(root,proof.registration.name)
    owner=current_sid()
    decode_service_seal(proof.bytes(),expected_id=proof.intent_id,expected_root=proof.root_identity,
                        expected_admin=owner)
    return _write_private_reset_evidence(root,_seal_leaf(proof),proof.root_identity,owner,proof.bytes(),
                                         authorized=authorized)


def _read_native_seal(root, *, expected_id, expected_root, expected_admin, expected_seal_identity, registration_name):
    from .windows_security import current_sid, _hold_windows_reset_evidence
    _require_native_seal_root(root,registration_name)
    if not _valid_text(expected_id,_ID) or current_sid()!=expected_admin:
        raise StalePlan("Service seal owner changed")
    leaf=".awqm-reset-service-seal-"+expected_id
    with _hold_windows_reset_evidence(root,leaf,expected_root,expected_admin,include_identity=True) as evidence:
        identity,data=evidence
        if identity!=_identity(expected_seal_identity) or identity==_identity(expected_root):
            raise StalePlan("Service seal file identity changed")
        proof=decode_service_seal(data,expected_id=expected_id,expected_root=expected_root,
                                  expected_admin=expected_admin)
        if proof.registration.name!=registration_name:
            raise StalePlan("Service seal registration changed")
        return proof
