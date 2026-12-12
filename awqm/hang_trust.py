"""Explicit, offline verification of a management endpoint's public SSH key."""
import base64
import hmac
import re
from threading import RLock

from .fs_safe import atomic_write_bytes

_WRITE = RLock()
_ALGORITHMS = {"ssh-ed25519","ecdsa-sha2-nistp256","ecdsa-sha2-nistp384","ecdsa-sha2-nistp521","ssh-rsa"}


def approved_key(public_key, expected):
    import paramiko
    if (not isinstance(public_key,str) or len(public_key)>16384 or not public_key.isascii()
            or not isinstance(expected,str) or not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]",expected)):
        raise ValueError("검증한 공개 키와 SHA256 지문을 확인하세요.")
    parts=public_key.split()
    if len(parts)!=2 or parts[0] not in _ALGORITHMS or "\n" in public_key or "\r" in public_key:
        raise ValueError("공개 키의 알고리즘과 Base64 값만 입력하세요.")
    try:
        raw=base64.b64decode(parts[1],validate=True)
        key=paramiko.PKey.from_type_string(parts[0],raw)
    except Exception:
        raise ValueError("지원되는 SSH 공개 키를 확인하세요.") from None
    if (key.get_name()!=parts[0] or key.asbytes()!=raw or not hmac.compare_digest(key.fingerprint,expected)
            or (key.get_name()=="ssh-rsa" and key.get_bits()<2048)):
        raise ValueError("신뢰 경로에서 확인한 SHA256 지문과 공개 키가 일치해야 합니다.")
    return key


def approve_service_key(path, ip, public_key, expected):
    """Update one exact registered IP only; aliases, wildcards and revocations remain administrator-managed."""
    from .device_profiles import _host_matches, _known_keys
    key=approved_key(public_key,expected)
    with _WRITE:
        if path.is_symlink() or not path.is_file() or path.stat().st_size>1024*1024:
            raise ValueError("보호된 known_hosts 파일을 확인하세요.")
        trusted,revoked=_known_keys(path,ip)
        if expected in revoked:
            raise ValueError("관리자가 폐기한 키입니다.")
        original=path.read_bytes()
        lines=original.decode("utf-8-sig").splitlines(keepends=True)
        replacement=ip+" "+key.get_name()+" "+key.get_base64()+"\n"
        kept=[]
        replaced=False
        for line in lines:
            parts=line.strip().split()
            if not parts or parts[0].startswith(("#","@")) or not _host_matches(parts[0],ip):
                kept.append(line)
                continue
            if parts[0]!=ip:
                if {k.fingerprint for k in trusted if k.fingerprint not in revoked} == {expected}:
                    return
                raise ValueError("별칭이나 공유 패턴의 SSH 키는 현장 관리자가 해당 파일에서 갱신해야 합니다.")
            if not replaced:
                kept.append(replacement)
                replaced=True
        if not replaced:
            if kept and not kept[-1].endswith(("\n","\r")):
                kept[-1]+="\n"
            kept.append(replacement)
        data="".join(kept).encode("utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8")
        if original==data:
            return
        if path.read_bytes()!=original:
            raise ValueError("변경된 known_hosts를 다시 확인하세요.")
        atomic_write_bytes(path,data)

