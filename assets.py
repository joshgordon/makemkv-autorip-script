"""Cache busting for the dashboard's static files.

Pages are sent with every /static/... link stamped with a short hash of that
file's contents (/static/app.css?v=3f9a1c2b0e). Browsers can then keep the
files forever: an upgrade changes the hash, so the next page load asks for a
new URL. The pages themselves are always revalidated.

The website build (packaging/build-site.py) uses the same function for the
landing page and the dashboard demo.
"""

import hashlib
import re
from pathlib import Path

# href="/static/app.css", src="../static/app.js", href="static/logo.svg", ...
_REF = re.compile(r'\b((?:href|src)=")((?:\.\./|/)?static/)([^"?#]+)(")')
_hashes = {}  # path -> ((mtime_ns, size), hash)

IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"


def file_hash(path):
    """First 10 hex digits of the file's SHA-256, cached until it changes."""
    path = Path(path)
    st = path.stat()
    stamp = (st.st_mtime_ns, st.st_size)
    cached = _hashes.get(path)
    if cached and cached[0] == stamp:
        return cached[1]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
    _hashes[path] = (stamp, digest)
    return digest


def version_refs(html, static_dir):
    """Add ?v=<hash> to every static/ link in html whose file exists."""
    static_dir = Path(static_dir)

    def stamp(m):
        target = static_dir / m.group(3)
        if not target.is_file():
            return m.group(0)
        return f"{m.group(1)}{m.group(2)}{m.group(3)}?v={file_hash(target)}{m.group(4)}"

    return _REF.sub(stamp, html)
