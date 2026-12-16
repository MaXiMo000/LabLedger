"""The app's own content policy, which lives in host config rather than code.

The API's headers are set in `main.py` and tested with it. The single-page
app's are set by whatever serves its files: Render in production
(`render.yaml`) and nginx in the local demo (`frontend/nginx.conf`). A comment
once claimed the app had a policy when neither did, so the claim is checked.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def render_header(name: str) -> str:
    text = (ROOT / "render.yaml").read_text()
    m = re.search(rf"name: {re.escape(name)}\n\s+value: (.+)", text)
    assert m, f"render.yaml sets no {name} for the static site"
    return m.group(1).strip().strip('"')


def nginx_header(name: str) -> str:
    text = (ROOT / "frontend" / "nginx.conf").read_text()
    m = re.search(rf"add_header {re.escape(name)} (.+?) always;", text)
    assert m, f"nginx.conf sets no {name}"
    return m.group(1).strip().strip('"')


def test_the_app_cannot_be_framed():
    for header in (render_header, nginx_header):
        assert "frame-ancestors 'none'" in header("Content-Security-Policy")
        assert header("X-Frame-Options") == "DENY"


def test_the_policy_allows_no_third_party_and_no_inline_code():
    csp = render_header("Content-Security-Policy")
    directives = dict(d.strip().split(" ", 1) for d in csp.split(";"))
    assert directives["default-src"] == "'self'"
    assert directives["script-src"] == "'self'"
    assert directives["style-src"] == "'self'"
    assert "unsafe" not in csp and "http" not in csp


def test_production_and_the_demo_serve_the_same_policy():
    for name in ("Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options",
                 "Referrer-Policy", "Permissions-Policy", "Cross-Origin-Opener-Policy"):
        assert render_header(name) == nginx_header(name), name


def test_fonts_are_served_from_the_app_itself():
    """A Google Fonts stylesheet would need a third-party exception in the
    policy, and tell that third party about every visit."""
    index = (ROOT / "frontend" / "index.html").read_text()
    assert "fonts.googleapis.com" not in index and "fonts.gstatic.com" not in index


def test_production_publishes_no_api_map():
    """/docs, /redoc and /openapi.json list every route and parameter: a help
    while building, and only a help to someone probing a live deployment."""
    import os
    import subprocess
    import sys

    probe = ("from app.main import app; from fastapi.testclient import TestClient; "
             "c = TestClient(app); "
             "print([c.get(p).status_code for p in ('/docs', '/redoc', '/openapi.json')])")
    def statuses(env: str) -> str:
        return subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                              cwd=ROOT / "backend", env={**os.environ, "ENV": env},
                              check=True).stdout.strip()

    assert statuses("development") == "[200, 200, 200]"
    assert statuses("production") == "[404, 404, 404]"
