#!/usr/bin/env python3
"""Local preview of the website that never shows outdated pages.

`python3 -m http.server` lets browsers keep pages and scripts for hours without asking
for a newer version, so changes (e.g. after build_program.py) may not show up.
This server tells the browser to check for a new version on every load.

Usage (from the conference folder):
  python3 scripts/serve.py          # http://localhost:8000
  python3 scripts/serve.py 8765     # other port
"""
import functools
import http.server
import sys
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent


class NoCacheHandler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    handler = functools.partial(NoCacheHandler, directory=str(SITE))
    with http.server.ThreadingHTTPServer(("localhost", port), handler) as server:
        print(f"Website: http://localhost:{port}/program.html  (Ctrl+C to stop)")
        server.serve_forever()


if __name__ == "__main__":
    main()
