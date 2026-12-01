"""Exact filters for already-public diagnostic search fields.

No raw device or client identifier is accepted as a new search field.
Controller IDs are case-sensitive, matching their configured identity.
"""
import re

_CONTROLLER = re.compile(r"[A-Za-z0-9_.-]{1,64}", re.ASCII)
_BANDS = frozenset(("2.4GHz", "5GHz", "6GHz"))


def validate_filters(controller="", band=""):
    if not isinstance(controller, str) or (controller and not _CONTROLLER.fullmatch(controller)):
        raise ValueError("invalid controller filter")
    if not isinstance(band, str) or (band and band not in _BANDS):
        raise ValueError("invalid band filter")


def matches(row, controller="", band=""):
    return (not controller or row["controller"] == controller) and (not band or row["band"] == band)
