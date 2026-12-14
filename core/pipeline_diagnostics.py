"""Structured secondary failures; never mutate the primary exception message."""


def record_secondary_failure(primary, operation, failure):
    """Attach diagnostic metadata without changing args, str() or __notes__."""
    detail = {"operation": operation, "type": type(failure).__name__}
    reason = getattr(failure, "media_reason", None)
    if reason is not None:
        detail["media_reason"] = reason
    if not hasattr(primary, "secondary_errors"):
        primary.secondary_errors = []
    primary.secondary_errors.append(detail)
    return detail
