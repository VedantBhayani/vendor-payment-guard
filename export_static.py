"""Save the public pages (front page + agent logs) as static HTML in docs/.

Why: the 3-second replay must load instantly. Static pages never sleep, so they go on a free
static host (GitHub Pages serves docs/). Only "Try it" needs the live app, on a free server
that may take a minute to wake.

  python export_static.py --try-url https://<your-app>.onrender.com --author "Your Name" --github https://github.com/<you>/<repo>

Re-run after any change to the demo or the recorded evidence.
"""

import argparse
import os
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent / "docs"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--try-url", required=True, help="base URL of the live app, e.g. https://x.onrender.com")
    ap.add_argument("--author", default="")
    ap.add_argument("--github", default="")
    a = ap.parse_args()
    try_url = a.try_url.rstrip("/")

    # app.py reads these at import time
    os.environ["AUTHOR_NAME"], os.environ["GITHUB_URL"] = a.author, a.github
    os.environ["GUARD_MODE"] = "governed"
    from fastapi.testclient import TestClient
    import app

    client = TestClient(app.app)
    tags = sorted(p.stem.removeprefix("run_") for p in app.EVIDENCE_DIR.glob("run_*.json"))
    pages = {"index.html": "/", "logs.html": "/agent-run"}
    pages.update({f"log-{t}.html": f"/agent-run?run={t}" for t in tags})

    def rewrite(html: str) -> str:
        html = re.sub(r'href="/agent-run\?run=([\w-]+)"', r'href="log-\1.html"', html)
        html = html.replace('href="/agent-run"', 'href="logs.html"')
        html = html.replace('href="/login"', f'href="{try_url}/login"')
        html = html.replace('href="/"', 'href="index.html"')
        left = re.findall(r'(?:href|src|action)="(/[^"/][^"]*)"', html)
        if left:
            sys.exit(f"unconverted local links: {sorted(set(left))}")
        return html

    OUT.mkdir(exist_ok=True)
    for name, url in pages.items():
        r = client.get(url)
        if r.status_code != 200:
            sys.exit(f"{url} returned {r.status_code}")
        (OUT / name).write_text(rewrite(r.text), encoding="utf-8")
        print(f"  {name:32} {len(r.text) // 1024} KB")
    for f in OUT.glob("*.html"):                            # every internal link must exist
        for target in re.findall(r'href="([\w-]+\.html)"', f.read_text(encoding="utf-8")):
            if not (OUT / target).exists():
                sys.exit(f"{f.name} links to missing {target}")
    (OUT / ".nojekyll").write_text("", encoding="utf-8")   # serve files as-is
    print(f"Wrote {len(pages)} pages to {OUT}. Try it -> {try_url}/login")


if __name__ == "__main__":
    main()
