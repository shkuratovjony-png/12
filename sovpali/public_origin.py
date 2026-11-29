"""Configured browser origin for checkout URLs and same-origin checks."""
import os
import re
from urllib.parse import urlsplit


# Telegram and the acquiring bank both need an absolute public HTTPS URL.
# An incoming Host or forwarded header never selects the payment return site.
_HTTPS_ORIGIN = re.compile(
    r"https://(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]+)?/?",
    re.ASCII | re.IGNORECASE,
)


def public_origin():
    raw = os.getenv("WEBHOOK_BASE_URL", "").strip()
    if not _HTTPS_ORIGIN.fullmatch(raw):
        return ""
    try:
        url = urlsplit(raw)
        port = url.port
    except ValueError:
        return ""
    host = url.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    else:
        if any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
               for label in host.split(".")):
            return ""
    return f"https://{host}" if port in (None, 443) else f"https://{host}:{port}"
