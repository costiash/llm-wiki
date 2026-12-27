"""Read-only stdlib HTTP server for `llm-wiki view`."""

from __future__ import annotations

import json
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from llm_wiki.state import Wiki
from llm_wiki.viewer import app, data, html, styles

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
_CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:"


class ViewerServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying the opened Wiki and host policy."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], wiki: Wiki) -> None:
        self.wiki = wiki
        self.loopback_only = server_address[0] in _LOOPBACK_HOSTS
        super().__init__(server_address, _Handler)


class _Handler(BaseHTTPRequestHandler):
    server: ViewerServer

    def do_GET(self) -> None:
        self._serve(head_only=False)

    def do_HEAD(self) -> None:
        self._serve(head_only=True)

    def _serve(self, *, head_only: bool) -> None:
        if not self._allowed_host():
            self._send(HTTPStatus.FORBIDDEN, "text/plain; charset=utf-8", b"Forbidden host header\n",
                       head_only=head_only)
            return
        route = urlsplit(self.path).path
        if route == "/":
            self._send(HTTPStatus.OK, "text/html; charset=utf-8", html.render(self.server.wiki).encode("utf-8"),
                       head_only=head_only)
        elif route == "/styles.css":
            self._send(HTTPStatus.OK, "text/css; charset=utf-8", styles.CSS.encode("utf-8"), head_only=head_only)
        elif route == "/app.js":
            self._send(HTTPStatus.OK, "application/javascript; charset=utf-8", app.JS.encode("utf-8"),
                       head_only=head_only)
        elif route == "/api/vault":
            payload = json.dumps(data.snapshot(self.server.wiki), ensure_ascii=False).encode("utf-8")
            self._send(HTTPStatus.OK, "application/json; charset=utf-8", payload, head_only=head_only)
        elif route == "/api/fingerprint":
            payload = json.dumps({"fingerprint": data.fingerprint(self.server.wiki.vault)}).encode("utf-8")
            self._send(HTTPStatus.OK, "application/json; charset=utf-8", payload, head_only=head_only)
        else:
            self._send(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"Not found\n", head_only=head_only)

    def _allowed_host(self) -> bool:
        if not self.server.loopback_only:
            return True
        host = (self.headers.get("Host") or "").strip()
        if not host:
            return True
        name = host.partition("]")[0] + "]" if host.startswith("[") else host.partition(":")[0]
        return name.lower() in _LOOPBACK_HOSTS

    def _send(self, status: HTTPStatus, content_type: str, body: bytes, *, head_only: bool) -> None:
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", _CSP)
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ARG002 - quiet local UI server
        return


def make_server(wiki: Wiki, host: str = "127.0.0.1", port: int = 0) -> ViewerServer:
    """Create a read-only localhost HTTP server bound to (host, port)."""
    return ViewerServer((host, port), wiki)


def serve(wiki: Wiki, *, host: str = "127.0.0.1", port: int = 0, open_browser: bool = True) -> None:
    """Run the localhost viewer until interrupted."""
    server = make_server(wiki, host=host, port=port)
    bound_host, bound_port = server.server_address[:2]
    shown_host = "127.0.0.1" if str(bound_host) in {"", "0.0.0.0"} else str(bound_host)  # noqa: S104 - display only
    url = f"http://{shown_host}:{bound_port}/"
    print(f"Serving {wiki.config.name} at {url} (read-only; Ctrl+C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    finally:
        server.server_close()
