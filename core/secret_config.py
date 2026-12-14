"""Fail-closed secret validation; never log credential values."""
import os


def require_secret(name, value=None):
    value = os.getenv(name) if value is None else value
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or any(c in value for c in "\r\n") or value.lower() in {
                "cluecon", "pro-climate-dialer-api-key-change-me",
                "replace_with_staging_esl_secret", "your-yandex-api-key-here",
            } or value.upper().startswith("REPLACE_WITH_")):
        raise RuntimeError(f"{name}: required non-default secret is missing or invalid")
    return value


def require_loopback(host):
    # No DNS resolution or localhost aliases.
    if host not in ("127.0.0.1", "::1"):
        raise ValueError("ESL must use a numeric loopback address")
    return host


def validate_middleware_startup():
    require_loopback(os.getenv("ESL_HOST", "127.0.0.1"))
    require_secret("ESL_PASSWORD")
    require_secret("API_KEY")
    require_secret("YANDEX_API_KEY")
