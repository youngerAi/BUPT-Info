#!/usr/bin/env python3
from __future__ import annotations

import os
import socket
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import webview


ROOT_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from page.server import BUPTInfoHandler  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def main() -> int:
    os.environ.setdefault("BUPT_AGENT_PROFILE", "flash_no_think")
    port = _free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), BUPTInfoHandler)
    thread = threading.Thread(target=server.serve_forever, name="BUPTInfoServer", daemon=True)
    thread.start()

    try:
        webview.create_window(
            "BUPT Info",
            f"http://127.0.0.1:{port}",
            width=980,
            height=760,
            min_size=(720, 520),
        )
        webview.start(debug=False)
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
