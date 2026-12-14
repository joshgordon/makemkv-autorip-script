#!/usr/bin/env python3
"""Build the website that's published alongside the apt repository.

    packaging/build-site.py OUTDIR BASE_URL LATEST_DEB

Writes into OUTDIR (which already holds the apt repository):
  index.html, site.css   the landing page, from site/
  demo/                  the real dashboard (static/index.html) running on a
                         pretend server (site/demo.js), entirely in the browser
  static/                the dashboard's files, used by the demo
"""

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import assets  # noqa: E402  (cache-busting ?v= hashes, shared with the dashboard)


def main(out, base_url, latest):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    base_url = base_url.rstrip("/")

    page = (ROOT / "site" / "index.html").read_text()
    page = page.replace("{{URL}}", base_url).replace("{{LATEST}}", latest)
    leftover = re.findall(r"\{\{\w+\}\}", page)
    if leftover:
        raise SystemExit(f"unfilled placeholders in site/index.html: {leftover}")
    for name in ("site.css", "apple-touch-icon.png", "og-image.jpg", "logo-square.svg"):
        shutil.copy2(ROOT / "site" / name, out / name)

    # The dashboard's own files, exactly as the package ships them.
    if (out / "static").exists():
        shutil.rmtree(out / "static")
    shutil.copytree(ROOT / "static", out / "static")
    css_v = assets.file_hash(out / "site.css")
    page = assets.version_refs(page, out / "static").replace('href="site.css"', f'href="site.css?v={css_v}"')
    (out / "index.html").write_text(page)

    # demo/: the dashboard page with relative asset paths (the site may not be
    # at the root of its host) and the pretend server loaded before app.js.
    demo = (ROOT / "static" / "index.html").read_text().replace('"/static/', '"../static/')
    marker = '<script src="../static/app.js"></script>'
    if marker not in demo:
        raise SystemExit("static/index.html no longer loads app.js the way build-site.py expects")
    demo_v = assets.file_hash(ROOT / "site" / "demo.js")
    demo = demo.replace(marker, f'<script src="demo.js?v={demo_v}"></script>\n' + marker)
    # No settings page or login in the demo.
    demo = demo.replace("</head>", "<style>.topnav { display: none; }</style>\n</head>")
    (out / "demo").mkdir(exist_ok=True)
    demo = assets.version_refs(demo, out / "static")
    (out / "demo" / "index.html").write_text(demo)
    shutil.copy2(ROOT / "site" / "demo.js", out / "demo" / "demo.js")
    print(f"website written to {out}")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
