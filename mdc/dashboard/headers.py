"""Security headers added to every dashboard response (spec S.9 item 5).

The values are fixed strings, not configuration: a header that can be
switched off by a config typo is not a control. ``Referrer-Policy`` is
``same-origin`` rather than ``no-referrer`` on purpose (S.9 item 10): under
``no-referrer`` browsers send ``Origin: null`` on the page's own POSTs and the
Origin-based CSRF check would reject the dashboard's own requests.
"""

from __future__ import annotations

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)

SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "same-origin"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
)


def security_headers(path: str) -> list[tuple[str, str]]:
    """The headers for a response to ``path``.

    API responses (``/api/...``) also get ``Cache-Control: no-store`` so a
    shared machine never keeps worker data or the CSRF token in its cache.
    """
    headers = list(SECURITY_HEADERS)
    if path == "/api" or path.startswith("/api/"):
        headers.append(("Cache-Control", "no-store"))
    return headers
