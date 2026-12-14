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


def main(out, base_url, latest):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    base_url = base_url.rstrip("/")

    page = (ROOT / "site" / "index.html").read_text()
    page = page.replace("{{URL}}", base_url).replace("{{LATEST}}", latest)
    leftover = re.findall(r"\{\{\w+\}\}", page)
    if leftover:
        raise SystemExit(f"unfilled placeholders in site/index.html: {leftover}")
    (out / "index.html").write_text(page)
    for name in ("site.css", "apple-touch-icon.png", "og-image.jpg", "logo-square.svg"):
        shutil.copy2(ROOT / "site" / name, out / name)

    # The dashboard's own files, exactly as the package ships them.
    if (out / "static").exists():
        shutil.rmtree(out / "static")
    shutil.copytree(ROOT / "static", out / "static")

    # demo/: the dashboard page with relative asset paths (the site may not be
    # at the root of its host) and the pretend server loaded before app.js.
    demo = (ROOT / "static" / "index.html").read_text().replace('"/static/', '"../static/')
    marker = '<script src="../static/app.js"></script>'
    if marker not in demo:
        raise SystemExit("static/index.html no longer loads app.js the way build-site.py expects")
    demo = demo.replace(marker, '<script src="demo.js"></script>\n' + marker)
    # No settings page or login in the demo.
    demo = demo.replace("</head>", "<style>.topnav { display: none; }</style>\n</head>")
    (out / "demo").mkdir(exist_ok=True)
    (out / "demo" / "index.html").write_text(demo)
    shutil.copy2(ROOT / "site" / "demo.js", out / "demo" / "demo.js")
    print(f"website written to {out}")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
