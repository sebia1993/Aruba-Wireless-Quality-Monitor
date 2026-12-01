"""Local, read-only identification of the connected Aruba controller."""
import re

from .collector import DENIED, UNSUPPORTED
from .ssh_shell import is_ssh_disconnect


def valid_hostname(value):
    """AOS 8 allows up to 63 characters, including spaces and punctuation."""
    return (isinstance(value, str) and 1 <= len(value) <= 63
            and value.strip() == value and value.isprintable() and "\ufffd" not in value)


def lookup_hostname(session):
    """Return a verified name and outcome without leaking the CLI reply."""
    try:
        reply = session.run("show hostname", timeout=10, idle_timeout=10)
    except Exception as exc:
        return None, "transport_error" if is_ssh_disconnect(exc) else "stream_error"
    if not isinstance(reply, str):
        return None, "parse_error"
    if DENIED.search(reply):
        return None, "permission_denied"
    if UNSUPPORTED.search(reply):
        return None, "unsupported"
    match = re.fullmatch(r"hostname is[ \t]+([^\r\n]+)", reply.strip(" \t\r\n"), re.I)
    if match and valid_hostname(match[1]):
        return match[1], "confirmed"
    return None, "parse_error"
