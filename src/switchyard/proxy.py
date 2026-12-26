from __future__ import annotations

import http.client
import json
import os
import socket
from http.client import HTTPMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

from .config import validate_loopback_host
from .registry import Registry
from .utils import process_matches


HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "trailers",
    "transfer-encoding",
    "upgrade",
}


def _hop_headers(headers: HTTPMessage) -> set[str]:
    return HOP_BY_HOP | {
        token.strip().lower()
        for value in headers.get_all("Connection", [])
        for token in value.split(",")
    }


class _IPv6Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def _serve(host: str, port: int, handler: type[BaseHTTPRequestHandler]) -> None:
    server_type = _IPv6Server if host == "::1" else ThreadingHTTPServer
    with server_type((host, port), handler) as server:
        server.serve_forever()


class _Forwarder(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_PUT(self) -> None:
        self._handle()

    def do_PATCH(self) -> None:
        self._handle()

    def do_DELETE(self) -> None:
        self._handle()

    def do_HEAD(self) -> None:
        self._handle()

    def do_OPTIONS(self) -> None:
        self._handle()

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _forward(
        self, host: str, port: int, metadata: dict[str, str], identity: dict[str, object] | None = None,
    ) -> None:
        if "Transfer-Encoding" in self.headers:
            self._send_text(501, "Switchyard does not support transfer-encoded requests\n")
            return
        lengths = self.headers.get_all("Content-Length", [])
        raw_length = lengths[0] if lengths else "0"
        if len(lengths) > 1 or not raw_length.isascii() or not raw_length.isdecimal() or len(raw_length) > 19:
            self._send_text(400, "Invalid Content-Length\n")
            return

        excluded = _hop_headers(self.headers) | {
            "host", "content-length", "x-forwarded-host", "x-forwarded-proto",
            "x-switchyard-service", "x-switchyard-branch",
        }
        headers = {k: v for k, v in self.headers.items() if k.lower() not in excluded}
        headers.update(metadata)
        headers["Host"] = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        headers["X-Forwarded-Host"] = self.headers.get("Host", "")
        headers["X-Forwarded-Proto"] = "http"
        if lengths:
            headers["Content-Length"] = raw_length

        conn = http.client.HTTPConnection(host, port, timeout=60)
        started = False
        try:
            if identity is not None:
                conn.connect()
                # Pin the socket before rechecking. No HTTP bytes may go to
                # a replacement that bound the port during connect.
                if not process_matches(identity):
                    self._send_text(502, "Switchyard backend is stale\n")
                    return
            conn.request(self.command, self.path, headers=headers)
            remaining = int(raw_length)
            while remaining:
                chunk = self.rfile.read1(min(remaining, 65536))
                if not chunk:
                    self._send_text(400, "Incomplete request body\n")
                    return
                conn.send(chunk)
                remaining -= len(chunk)
            with conn.getresponse() as response:
                codings = response.headers.get_all("Transfer-Encoding", [])
                if codings and (len(codings) != 1 or not response.chunked):
                    self._send_text(502, "Unsupported backend transfer coding\n")
                    return
                lengths = response.headers.get_all("Content-Length", [])
                if lengths and (
                    len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal()
                    or "Transfer-Encoding" in response.headers
                ):
                    self._send_text(502, "Invalid backend response length\n")
                    return
                started = True
                self.send_response(response.status, response.reason)
                excluded = _hop_headers(response.headers)
                for key, value in response.getheaders():
                    if key.lower() not in excluded and key.lower() != "content-length":
                        self.send_header(key, value)
                # http.client decodes chunks. Reframe them for HTTP/1.1 so
                # an upstream failure cannot look like a successful EOF.
                has_body = self.command != "HEAD" and response.status not in (204, 304)
                chunked = has_body and response.chunked and self.request_version == "HTTP/1.1"
                if self.command == "HEAD" or response.status == 304:
                    length = response.getheader("Content-Length")
                    if length and length.isdecimal():
                        self.send_header("Content-Length", length)
                elif chunked:
                    self.send_header("Transfer-Encoding", "chunked")
                elif has_body:
                    if response.length is None:
                        self.close_connection = True
                        self.send_header("Connection", "close")
                    else:
                        self.send_header("Content-Length", str(response.length))
                self.end_headers()
                if has_body:
                    while chunk := response.read1(65536):
                        if chunked:
                            self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                        else:
                            self.wfile.write(chunk)
                    if chunked:
                        self.wfile.write(b"0\r\n\r\n")
                    if response.length:
                        self.close_connection = True
        except (OSError, http.client.HTTPException, ValueError):
            self.close_connection = True
            if not started:
                self._send_text(502, "Switchyard could not reach backend\n")
        finally:
            conn.close()

    def _send_text(self, code: int, text: str, content_type: str = "text/plain; charset=utf-8") -> None:
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        # Early responses may leave unread request bytes on this connection.
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


class SwitchyardProxyHandler(_Forwarder):
    registry_home: ClassVar[Path | None] = None

    def _handle(self) -> None:
        if self.path == "/__switchyard/health":
            home = str(self.registry_home.expanduser().resolve()) if self.registry_home else ""
            payload = {"ok": True, "name": "switchyard-proxy", "registry_home": home}
            self._send_text(200, json.dumps(payload), "application/json")
            return

        host = self.headers.get("Host", "")
        hostname = host.partition(":")[0].lower()
        if not hostname or len(self.headers.get_all("Host", [])) != 1:
            self._send_text(400, "Expected one Host header\n")
            return
        registry = Registry(self.registry_home, create=False)
        route = registry.find_route(host, self.server.server_port)
        if not route:
            self._send_text(502, f"Switchyard has no unique route for Host: {host}\n")
            return
        try:
            backend = validate_loopback_host(route.get("backend_host", "127.0.0.1"), "registry backend_host")
        except ValueError:
            self._send_text(502, "Switchyard refused non-loopback backend route\n")
            return
        port = route.get("port")
        if type(port) is not int or not 1 <= port <= 65535 or port == self.server.server_port:
            self._send_text(502, "Switchyard refused invalid backend port\n")
            return
        # find_route verified this identity before connect. Recheck the
        # same snapshot even if another registration replaces the route.
        self._forward(backend, port, {
            "X-Switchyard-Service": str(route.get("service", "")),
            "X-Switchyard-Branch": str(route.get("branch", "")),
        }, identity=route)


def serve(host: str, port: int, registry_home: Path | None = None) -> None:
    class Handler(SwitchyardProxyHandler):
        pass

    Handler.registry_home = registry_home
    _serve(host, port, Handler)


class FixedTargetProxyHandler(_Forwarder):
    target_host: ClassVar[str] = "127.0.0.1"
    target_port: ClassVar[int] = 0
    target_identity: ClassVar[dict[str, object] | None] = None

    def _handle(self) -> None:
        if self.target_identity is not None and not process_matches(self.target_identity):
            self._send_text(502, "Switchyard backend is stale\n")
            return
        self._forward(self.target_host, self.target_port, {}, self.target_identity)


def serve_fixed(host: str, port: int, target_host: str, target_port: int) -> None:
    class Handler(FixedTargetProxyHandler):
        pass

    raw = os.environ.get("SWITCHYARD_FORWARD_IDENTITY")
    if raw is not None:
        identity = json.loads(raw)
        if (
            not isinstance(identity, dict)
            or set(identity) != {"pid", "process_identity"}
            or type(identity["pid"]) is not int
            or identity["pid"] <= 0
            or not isinstance(identity["process_identity"], str)
            or not identity["process_identity"].strip()
        ):
            raise ValueError("invalid Switchyard checkout backend identity")
        Handler.target_identity = identity
    Handler.target_host = target_host
    Handler.target_port = target_port
    _serve(host, port, Handler)
