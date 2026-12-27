"""Read-only desktop configuration summary."""


def operations_config_summary(root, *, now=None, profiles=()):
    """Return a read-only preflight summary of operational and field-approval manifests."""
    from .preflight import evaluate_preflight
    return evaluate_preflight(root, now=now, profiles=profiles)
