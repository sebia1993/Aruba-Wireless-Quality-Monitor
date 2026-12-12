"""Desktop client for the authorized service's private, pinned loopback endpoint."""
from contextlib import ExitStack
import hashlib
import hmac
import http.client
import json
import re
import socket
import ssl
import time
from pathlib import Path

from .service_config import safe_path


class LocalServiceUnavailable(RuntimeError):
    pass


def _descriptor():
    import msvcrt
    import win32security as w
    import win32service
    from win32com.shell import shell,shellcon
    from .windows_security import account_sid,current_sid
    # SCM identifies the trusted service identity without reading any
    # caller-selected path, credential, or locally supplied account name.
    with ExitStack() as stack:
        scm = win32service.OpenSCManager(None,None,win32service.SC_MANAGER_CONNECT)
        stack.callback(win32service.CloseServiceHandle,scm)
        service = win32service.OpenService(scm,"AWQM",win32service.SERVICE_QUERY_CONFIG | win32service.SERVICE_QUERY_STATUS)
        stack.callback(win32service.CloseServiceHandle,service)
        if win32service.QueryServiceStatus(service)[1] != win32service.SERVICE_RUNNING:
            raise LocalServiceUnavailable("service_owner_unavailable")
        service_sid = account_sid(win32service.QueryServiceConfig(service)[7])
    reader = current_sid()
    root = Path(shell.SHGetFolderPath(0,shellcon.CSIDL_COMMON_APPDATA,None,0)) / "AWQM"
    path = safe_path(root,"local-api/" + reader + ".json")
    trusted = {service_sid,"S-1-5-18","S-1-5-32-544"}
    with path.open("rb") as stream:
        sd = w.GetSecurityInfo(msvcrt.get_osfhandle(stream.fileno()),w.SE_FILE_OBJECT,
                               w.OWNER_SECURITY_INFORMATION | w.DACL_SECURITY_INFORMATION)
        if w.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner()) not in trusted:
            raise LocalServiceUnavailable("untrusted_service_descriptor")
        acl = sd.GetSecurityDescriptorDacl()
        if acl is None:
            raise LocalServiceUnavailable("untrusted_service_descriptor")
        for i in range(acl.GetAceCount()):
            ace = acl.GetAce(i)
            if len(ace)!=3 or ace[0][0] not in (0,1):
                raise LocalServiceUnavailable("untrusted_service_descriptor")
            sid = w.ConvertSidToStringSid(ace[2])
            if ace[0][0]==0 and sid not in trusted and (sid != reader or ace[1] & ~0x120089):
                raise LocalServiceUnavailable("untrusted_service_descriptor")
        raw = stream.read(32769)
    if len(raw)>32768:
        raise LocalServiceUnavailable("invalid_service_descriptor")
    return json.loads(raw)


def _send(descriptor, method, path, data, timeout):
    if (not isinstance(descriptor,dict) or set(descriptor)!={"version","token","port","hostname","cert","expires"}
            or descriptor["version"]!=1 or type(descriptor["port"]) is not int or not 1<=descriptor["port"]<=65535
            or type(descriptor["expires"]) is not int or time.time()>=descriptor["expires"]
            or not isinstance(descriptor["token"],str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",descriptor["token"])):
        raise LocalServiceUnavailable("invalid_service_descriptor")
    from .web_config import host_name
    hostname = host_name(descriptor["hostname"])
    cert = descriptor["cert"]
    expected = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert)).digest()
    tls = ssl.create_default_context(cadata=cert)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    payload = json.dumps({"method":method,"path":path,"data":data or {}},ensure_ascii=False,allow_nan=False).encode("utf-8")
    if len(payload) > 32768:
        raise ValueError("delegation request too large")
    # Connect only to loopback. Authenticate the service's exact certificate
    # and certificate hostname before releasing even the request headers.
    with socket.create_connection(("127.0.0.1",descriptor["port"]),timeout=timeout) as sock:
        with tls.wrap_socket(sock,server_hostname=hostname) as verified:
            if not hmac.compare_digest(hashlib.sha256(verified.getpeercert(binary_form=True)).digest(),expected):
                raise LocalServiceUnavailable("untrusted_service_endpoint")
            connection = http.client.HTTPConnection("127.0.0.1",descriptor["port"],timeout=timeout)
            connection.sock = verified
            try:
                connection.request("POST","/v1",body=payload,headers={"Content-Type":"application/json",
                             "Authorization":"Bearer " + descriptor["token"]})
                response = connection.getresponse()
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw)>2*1024*1024:
                    raise LocalServiceUnavailable("invalid_service_response")
                value=json.loads(raw)
                if not isinstance(value,dict):
                    raise LocalServiceUnavailable("invalid_service_response")
                return response.status,value
            finally:
                connection.close()


def service_request(method, path, data=None):
    try:
        return _send(_descriptor(),method,path,data,4)
    except Exception:
        # No retries of writes, URL redirects, CLI fallback, or direct DB writes.
        raise LocalServiceUnavailable("service_owner_unavailable") from None


def delegated_hang_request(devices, view, path, request):
    """Translate a desktop-only Radio token into the service's current physical AP."""
    from urllib.parse import urlencode
    from .ap_detail_target import binding_from_physical_id
    from .operations_queries import query_fields, target_id
    method = "POST" if "fields" in request else "GET"
    if method == "POST" and (not isinstance(request["fields"],dict) or path.query):
        raise ValueError("invalid delegated hang action")
    fields = dict(request.get("fields", {}))
    route = request["source"]
    query = query_fields(path, {"anchor"}, {"offset"}) if path.path == "/api/hang/ap" else {}
    anchor = query.get("anchor") or (fields.get("anchor") if path.path == "/api/hang/action" else None)
    if anchor:
        anchor = target_id(anchor)
        with view.lock:
            physical = view.ap_index.get(anchor)
            row = next((r for r in view.rows if r["id"] == anchor), None)
        target = next((p for p in devices.profiles.list() if row and p.id == row.get("controller")), None)
        if not physical or target is None:
            return 409, {"error":"hang_ap_unverified"}
        try:
            binding = binding_from_physical_id(physical)
        except (ValueError, RuntimeError):
            return 409, {"error":"hang_ap_unverified"}
        status, match = service_request("POST","/api/hang/resolve-anchor",{"binding":binding,"owner":target.host})
        if status != 200:
            return status, match
        authoritative = target_id(match.get("anchor"))
        if query:
            route = path.path + "?" + urlencode({**query, "anchor":authoritative})
        else:
            fields["anchor"] = authoritative
    return service_request(method, route, fields)
