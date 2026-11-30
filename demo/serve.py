#!/usr/bin/env python3
"""MapleLeaf M-Demo launcher: serve the demo directory on loopback.

Standard library only:

    python3 demo/serve.py            # http://127.0.0.1:8000
    python3 demo/serve.py 8123       # http://127.0.0.1:8123

Serves only files inside the ``demo/`` directory (the directory containing
this script), binds to 127.0.0.1 only, and never touches the network
devices.  Open the printed URL in Chromium or Firefox.
"""

from __future__ import annotations

import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent


class DemoHandler(SimpleHTTPRequestHandler):
    # Explicit types: macOS has no /etc/mime.types, so do not rely on the OS map.
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".html": "text/html; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json",
        ".woff2": "font/woff2",
        ".png": "image/png",
        ".svg": "image/svg+xml",
    }

    def end_headers(self) -> None:  # dev-friendly: always fresh replay.json
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:  # quieter console
        sys.stderr.write("  %s\n" % (fmt % args))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    port = int(argv[0]) if argv else 8000
    handler = partial(DemoHandler, directory=str(DEMO_DIR))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"MapleLeaf M-Demo: serving {DEMO_DIR}")
    print(f"Open {url}  (Ctrl+C stops the server)")
    if not (DEMO_DIR / "data" / "replay.json").is_file():
        print("note: demo/data/replay.json is missing — the page will show the")
        print("      export instructions. Run demo/export_replay.py first.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
