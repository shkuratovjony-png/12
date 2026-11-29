"""Offline origin validation for billing redirects and browser requests."""
import os
from unittest.mock import patch

from flask import Flask, session
from ozon_web_checkout import _csrf_ok
from public_origin import public_origin


def check(raw, expected):
    with patch.dict(os.environ, {"WEBHOOK_BASE_URL": raw}):
        assert public_origin() == expected, raw


for origin in ("https://one2-1o22.onrender.com", "https://sovpali.example",
               "https://xn--p1ai.example", "https://[2001:db8::1]:8443"):
    check(origin, origin)
check("https://SOVPALI.EXAMPLE:443/", "https://sovpali.example")
check("https://sovpali.example:8443/", "https://sovpali.example:8443")

for malformed in ("", "http://sovpali.example", "//sovpali.example",
                  "https://", "https://user@sovpali.example",
                  "https://sovpali.example/path", "https://sovpali.example?q=1",
                  "https://sovpali.example/#fragment", "https://sovpali.example?",
                  "https://sovpali.example:65536", "https://sovpali.example:broken",
                  "https://sovpali.example\\other", "https://sovpali.exa mple",
                  "https://sovpali..example", "https://[bad]"):
    check(malformed, "")
app = Flask(__name__)
app.secret_key = "offline-test"
target = "https://sovpali.example"
with patch.dict(os.environ, {"WEBHOOK_BASE_URL": target}):
    for origin, expected in ((target, True), ("https://one2-1o22.onrender.com", False),
                             ("https://untrusted.example", False), ("", True)):
        with app.test_request_context("/billing/create", method="POST",
                                      data={"csrf": "test"}, headers={"Origin": origin},
                                      base_url="http://internal-proxy"):
            session["billing_csrf"] = "test"
            assert _csrf_ok() is expected, origin
            session["billing_csrf"] = "wrong"
            assert not _csrf_ok()
print("[test] configurable public checkout origin and browser CSRF PASS", flush=True)
