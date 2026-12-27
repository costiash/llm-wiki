"""Read-only stdlib HTTP server for `llm-wiki view`."""

from __future__ import annotations

import contextlib
import ipaddress
import json
import re
import socket
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from llm_wiki.state import Wiki
from llm_wiki.viewer import app, data, html, styles

_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
    "img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_HOST_V6 = re.compile(r"^\[([^\]]+)\](?::(\d{1,5}))?$")
_HOST_PLAIN = re.compile(r"^([^:\s]+)(?::(\d{1,5}))?$")
_SOCKET_TIMEOUT = 10.0
_MAX_INFLIGHT = 16


def _is_loopback_name(host: str) -> bool:
    name = host.strip().lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _valid_loopback_host(header_value: str) -> bool:
    raw = header_value.strip()
    if not raw:
        return False
    match = _HOST_V6.fullmatch(raw) if raw.startswith("[") else _HOST_PLAIN.fullmatch(raw)
    if match is None:
        return False
    name, port_text = match.groups()
    if port_text is not None:
        port = int(port_text)
        if not 1 <= port <= 65535:
            return False
    return _is_loopback_name(name)


class ViewerServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying the opened Wiki, snapshot cache, and host policy."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], wiki: Wiki) -> None:
        host = server_address[0]
        if ":" in host:
            self.address_family = socket.AF_INET6
        self.wiki = wiki
        self.loopback_only = _is_loopback_name(host)
        self._cache_lock = threading.Lock()
        self._cached_fp = ""
        self._cached_payload = b""
        self._inflight = threading.BoundedSemaphore(_MAX_INFLIGHT)
        super().__init__(server_address, _Handler)

    def vault_json_bytes(self) -> bytes:
        fp = data.fingerprint(self.wiki.vault)
        with self._cache_lock:
            if fp == self._cached_fp and self._cached_payload:
                return self._cached_payload
        payload = json.dumps(data.snapshot(self.wiki), ensure_ascii=False).encode("utf-8")
        with self._cache_lock:
            self._cached_fp = fp
            self._cached_payload = payload
        return payload


class _Handler(BaseHTTPRequestHandler):
    server: ViewerServer

    def setup(self) -> None:
        self.request.settimeout(_SOCKET_TIMEOUT)
        super().setup()

    def version_string(self) -> str:
        return "llm-wiki"

    def do_GET(self) -> None:
        self._dispatch(head_only=False)

    def do_HEAD(self) -> None:
        self._dispatch(head_only=True)

    def do_POST(self) -> None:
        self._reject_method()

    def do_PUT(self) -> None:
        self._reject_method()

    def do_DELETE(self) -> None:
        self._reject_method()

    def do_PATCH(self) -> None:
        self._reject_method()

    def do_OPTIONS(self) -> None:
        self._reject_method()

    def _reject_method(self) -> None:
        if not self._allowed_request():
            self._send(HTTPStatus.FORBIDDEN, "text/plain; charset=utf-8", b"Forbidden request\n", head_only=False)
            return
        self._send(HTTPStatus.NOT_IMPLEMENTED, "text/plain; charset=utf-8", b"Read-only server\n", head_only=False)

    def _dispatch(self, *, head_only: bool) -> None:
        if not self.server._inflight.acquire(blocking=False):  # noqa: SLF001 - server concurrency cap
            self._send(HTTPStatus.SERVICE_UNAVAILABLE, "text/plain; charset=utf-8", b"Busy\n", head_only=head_only)
            return
        try:
            self._serve(head_only=head_only)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except Exception:  # noqa: BLE001 - keep local server responsive without leaking stack traces
            with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, "application/json; charset=utf-8",
                           b'{"error":"Unable to read vault snapshot"}', head_only=head_only)
        finally:
            self.server._inflight.release()  # noqa: SLF001

    def _serve(self, *, head_only: bool) -> None:
        if not self._allowed_request():
            self._send(HTTPStatus.FORBIDDEN, "text/plain; charset=utf-8", b"Forbidden request\n", head_only=head_only)
            return
        route = urlsplit(self.path).path
        if route == "/":
            self._send(HTTPStatus.OK, "text/html; charset=utf-8", html.render(self.server.wiki).encode("utf-8"),
                       head_only=head_only)
        elif route == "/theme.js":
            self._send(HTTPStatus.OK, "application/javascript; charset=utf-8", html.THEME_JS.encode("utf-8"),
                       head_only=head_only)
        elif route == "/styles.css":
            self._send(HTTPStatus.OK, "text/css; charset=utf-8", styles.CSS.encode("utf-8"), head_only=head_only)
        elif route == "/app.js":
            self._send(HTTPStatus.OK, "application/javascript; charset=utf-8", app.JS.encode("utf-8"),
                       head_only=head_only)
        elif route == "/api/vault":
            self._send(HTTPStatus.OK, "application/json; charset=utf-8", self.server.vault_json_bytes(),
                       head_only=head_only)
        elif route == "/api/fingerprint":
            payload = json.dumps({"fingerprint": data.fingerprint(self.server.wiki.vault)}).encode("utf-8")
            self._send(HTTPStatus.OK, "application/json; charset=utf-8", payload, head_only=head_only)
        else:
            self._send(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"Not found\n", head_only=head_only)

    def _allowed_request(self) -> bool:
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if fetch_site == "cross-site":
            return False
        if not self.server.loopback_only:
            return True
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or not _valid_loopback_host(hosts[0]):
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            parts = urlsplit(origin)
            if parts.scheme != "http" or not parts.netloc or not _valid_loopback_host(parts.netloc):
                return False
        return True

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:  # noqa: ARG002
        body = f"{code} {message or HTTPStatus(code).phrase}\n".encode()
        self._send(HTTPStatus(code), "text/plain; charset=utf-8", body, head_only=self.command == "HEAD")

    def _send(self, status: HTTPStatus, content_type: str, body: bytes, *, head_only: bool) -> None:
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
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
    host_str = str(bound_host)
    if not server.loopback_only:
        print(f"llm-wiki: warning: binding {host_str}:{bound_port} exposes this wiki on the network without auth",
              file=sys.stderr, flush=True)
    shown_host = f"[{host_str}]" if ":" in host_str else host_str
    url = f"http://{shown_host}:{bound_port}/"
    print(f"Serving {wiki.config.name} at {url} (read-only; Ctrl+C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    finally:
        server.server_close()
