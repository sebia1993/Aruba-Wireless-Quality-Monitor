"""Explicit, offline verification of a management endpoint's public SSH key."""
import base64
import hmac
import re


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
