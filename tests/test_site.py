"""The website build: landing page placeholders filled, and the dashboard demo
wired to its pretend server with paths that work below the site root."""
import subprocess
import sys

from conftest import ROOT as SCRATCH

REPO = __import__("pathlib").Path(__file__).resolve().parent.parent


def test_build_site():
    out = SCRATCH / "site"
    subprocess.run([sys.executable, str(REPO / "packaging" / "build-site.py"), str(out),
                    "https://example.test/", "ultimaterip_9.9.9_all.deb"], check=True, capture_output=True)
    page = (out / "index.html").read_text()
    assert "{{" not in page
    assert "curl -fsSL https://example.test/key.asc" in page
    assert '"deb [signed-by=/etc/apt/keyrings/ultimaterip.asc] https://example.test ./"' in page
    assert 'href="ultimaterip_9.9.9_all.deb"' in page

    demo = (out / "demo" / "index.html").read_text()
    assert '"/static/' not in demo
    assert demo.index('src="demo.js"') < demo.index('src="../static/app.js"')
    assert (out / "demo" / "demo.js").exists()
    assert (out / "static" / "app.js").read_text() == (REPO / "static" / "app.js").read_text()
