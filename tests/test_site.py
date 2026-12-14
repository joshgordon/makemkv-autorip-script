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
    assert demo.index('src="demo.js?v=') < demo.index('src="../static/app.js?v=')
    # every static file the pages link to is stamped with its content hash
    import re
    assert not re.search(r'(href|src)="[^"]*static/[^"?]+"', demo)
    assert re.search(r'src="static/logo\.svg\?v=[0-9a-f]{10}"', page)
    assert 'href="site.css?v=' in (out / "index.html").read_text()
    assert (out / "demo" / "demo.js").exists()
    assert (out / "static" / "app.js").read_text() == (REPO / "static" / "app.js").read_text()
