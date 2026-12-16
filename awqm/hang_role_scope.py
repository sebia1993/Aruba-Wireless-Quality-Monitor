"""Optional §0 field attestation. No vendor/example role text is shipped."""
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import re

from .collector import DENIED, UNSUPPORTED
from .cli_command_keys import ROLE_PROBE
from .field_validation import fingerprint
from .hang_roles import MD, MM, UNKNOWN
from .service_config import safe_path

HEX = re.compile(r"[0-9a-f]{64}")
FP = re.compile(r"SHA256:[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]")
BUILD = re.compile(r"(?<![A-Za-z0-9._])[0-9]{1,5}(?:\.[0-9]{1,5}){3}(?:[_-][0-9]{1,10})?(?![A-Za-z0-9._-])")


def literal_hash(text):
    return hashlib.sha256(text.replace("\r\n","\n").strip().encode("utf-8")).hexdigest()


def login_build_witnesses(greeting, size):
    """Hash only complete, printable build lines from this authenticated CLI opening."""
    if not isinstance(greeting,str) or not 0 < size <= 8192 or len(greeting)>8192 or "\ufffd" in greeting:
        return frozenset()
    lines = greeting.splitlines()
    if len(lines) > 128:
        return frozenset()
    return frozenset((literal_hash(line), match.group()) for line in lines
                     if len(line)<=512 and line.isprintable()
                     for match in BUILD.finditer(line))


def _digest_map(mapping):
    if not isinstance(mapping,dict) or not mapping or len(mapping)>8:
        raise ValueError("invalid role evidence")
    if any(not HEX.fullmatch(k) or v not in (MD,MM) for k,v in mapping.items()):
        raise ValueError("invalid role evidence")
    return dict(mapping)


@dataclass(frozen=True)
class _Scope:
    roleinfo: dict
    build: str
    account: str
    banner: str
    mode: str
    switches: object
    build_source: str
    login_line: str


def _text(value, limit):
    return isinstance(value,str) and 0 < len(value) <= limit and value.isprintable() and value == value.strip()


class FieldRoleProbe:
    def __init__(self, scopes):
        self.scopes = scopes

    def matches(self, ip, keys):
        return any((ip,key) in self.scopes for key in keys)

    def covers_ip(self, ip):
        return any(host == ip for host, _ in self.scopes)

    def conflicts(self, ip, keys):
        return self.covers_ip(ip) or any(key in keys for _, key in self.scopes)

    def confirms_context(self, session, ip, key):
        scope = self.scopes.get((ip,key))
        if scope is None:
            return False
        transport = session.transport.client.get_transport()
        if not (transport.is_authenticated() and transport.get_username() == scope.account
                and transport.remote_version == scope.banner and getattr(session,"prompt_mode",None) == scope.mode):
            return False
        if scope.build_source == "login_line":
            return (scope.login_line,scope.build) in getattr(session,"login_build_witnesses",())
        if scope.build_source == "roleinfo":
            # The sole authorized role query must establish both role and build.
            return True
        return scope.build in BUILD.findall(transport.remote_version)

    def can_reuse_context(self, session, ip, key):
        return self.scopes[(ip,key)].build_source != "roleinfo" and self.confirms_context(session,ip,key)

    @staticmethod
    def _read(session, name):
        reply = session.run_response(name,target=ROLE_PROBE,timeout=10,idle_timeout=10)
        evidence = reply.evidence
        if (evidence.command_key != name or evidence.source != "ssh" or evidence.sequence is None
                or evidence.prompt_status != "matched" or evidence.echo_status == "mismatch"
                or evidence.received_bytes is None or evidence.received_bytes > 65536
                or not isinstance(reply.text,str) or not reply.text or len(reply.text)>65536):
            return None
        return reply.text.replace("\r\n","\n").strip()

    def __call__(self, session, ip):
        key = getattr(session,"host_key_fingerprint",None) or fingerprint(session)
        scope = self.scopes.get((ip,key))
        if not self.confirms_context(session,ip,key):
            return UNKNOWN, "conflict"
        body = self._read(session,"show roleinfo")
        if body is None:
            return UNKNOWN,"incomplete"
        denied = bool(DENIED.search(body))
        unsupported = bool(UNSUPPORTED.search(body))
        if scope.build_source == "roleinfo" and (denied or unsupported or scope.build not in BUILD.findall(body)):
            return UNKNOWN,"build_unverified"
        if not (denied or unsupported):
            role = scope.roleinfo.get(literal_hash(body))
            return (role,"verified") if role else (UNKNOWN,"unmapped")
        if scope.switches is None:
            return UNKNOWN,"permission_denied" if denied else "unsupported"
        body = self._read(session,"show switches")
        if body is None or DENIED.search(body) or UNSUPPORTED.search(body):
            return UNKNOWN,"incomplete"
        header, column, mapping = scope.switches
        lines = [" ".join(line.split()) for line in body.splitlines()]
        if lines.count(header) != 1:
            return UNKNOWN,"incomplete"
        matches = []
        for line in lines[lines.index(header)+1:]:
            cells = line.split()
            if len(cells)>column and cells[column] == ip:
                matches.append(line)
        if len(matches)!=1:
            return UNKNOWN,"conflict"
        role = mapping.get(literal_hash(matches[0]))
        return (role,"verified") if role else (UNKNOWN,"unmapped")


def load_field_role_probe(root, *, allow_fallback=False):
    path = safe_path(root,"config/hang-role-scope.json")
    try:
        with path.open("rb") as stream:
            raw = stream.read(131073)
    except FileNotFoundError:
        return None
    if len(raw)>131072:
        raise ValueError("role attestation too large")
    data = json.loads(raw)
    if (type(data) is not dict or set(data)!={"version","nodes"} or type(data["version"]) is not int or data["version"]!=1
            or not isinstance(data["nodes"],list) or len(data["nodes"])>64):
        raise ValueError("invalid role attestation")
    scopes = {}
    for row in data["nodes"]:
        required = {"ip","fingerprint","approved_build","account","ssh_banner","prompt_mode","roleinfo"}
        if not isinstance(row,dict) or row.keys()-{"switches","build_source","login_build_line_sha256"} != required:
            raise ValueError("invalid role scope")
        ip = str(ipaddress.ip_address(row["ip"]))
        key = row["fingerprint"]
        if (not isinstance(key,str) or not FP.fullmatch(key) or (ip,key) in scopes
                or not _text(row["approved_build"],32) or not BUILD.fullmatch(row["approved_build"])
                or not _text(row["account"],128)
                or not _text(row["ssh_banner"],255) or not row["ssh_banner"].startswith("SSH-2.0-")
                or row["prompt_mode"] not in ("#",">")):
            raise ValueError("invalid role scope identity")
        source = row.get("build_source", "ssh_banner")
        login_line = row.get("login_build_line_sha256", "")
        if (source not in ("ssh_banner","login_line","roleinfo")
                or not isinstance(login_line,str)
                or (source=="login_line" and not HEX.fullmatch(login_line))
                or (source!="login_line" and "login_build_line_sha256" in row)):
            raise ValueError("invalid build witness scope")
        switches = None
        if "switches" in row:
            spec = row["switches"]
            if (not isinstance(spec,dict) or set(spec)!={"header","ip_column","self_rows"} or not _text(spec["header"],512)
                    or type(spec["ip_column"]) is not int or not 0<=spec["ip_column"]<32):
                raise ValueError("invalid self row scope")
            values = _digest_map(spec["self_rows"])
            if allow_fallback:
                switches = (" ".join(spec["header"].split()),spec["ip_column"],values)
        scopes[(ip,key)] = _Scope(_digest_map(row["roleinfo"]),row["approved_build"],row["account"],
                                  row["ssh_banner"],row["prompt_mode"],switches,source,login_line)
    return FieldRoleProbe(scopes)
