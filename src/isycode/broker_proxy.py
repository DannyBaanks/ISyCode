"""Loopback-only HTTP forwarder for a broker on an internal Docker network."""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit


MAX_BODY_BYTES = 1_048_576
MAX_RESPONSE_BYTES = 1_048_576
OPERATIONS = frozenset({
    "context", "symbols/search", "document-symbols", "definition", "references",
    "hover", "diagnostics", "semantic-slice", "callers", "callees", "implementations",
})
TOKEN_BYTES = 32
TOKEN_CHARS = (TOKEN_BYTES * 8 + 5) // 6


def _valid_access_token(value: Any) -> bool:
    return (isinstance(value, str) and len(value) == TOKEN_CHARS
            and all(char.isascii() and (char.isalnum() or char in "-_") for char in value))


def make_server(target_ip: str, port: int, access_token: str, *,
                connection_factory: Any = http.client.HTTPConnection) -> ThreadingHTTPServer:
    address = ipaddress.ip_address(target_ip)
    if address.version != 4 or not address.is_private:
        raise ValueError("broker target must be a private IPv4 address")
    if not _valid_access_token(access_token):
        raise ValueError("broker access token is invalid")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def _require_authorization(self) -> bool:
            values = self.headers.get_all("Authorization", [])
            expected = f"Bearer {access_token}"
            if len(values) == 1 and secrets.compare_digest(values[0], expected):
                return True
            self.send_response(401)
            self.send_header("WWW-Authenticate", "Bearer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            return False

        def _forward(self, method: str) -> None:
            if not self._require_authorization():
                return
            parsed = urlsplit(self.path)
            path = parsed.path
            if parsed.query or parsed.fragment or not (
                (method == "GET" and path == "/health")
                or (method == "POST" and path.startswith("/v1/")
                    and path[4:] in OPERATIONS)
            ):
                self.send_error(404)
                return

            body = b""
            if method == "POST":
                raw_length = self.headers.get("Content-Length", "")
                if not raw_length.isdigit() or int(raw_length) > MAX_BODY_BYTES:
                    self.send_error(413)
                    return
                if self.headers.get("Transfer-Encoding"):
                    self.send_error(400)
                    return
                body = self.rfile.read(int(raw_length))
                try:
                    payload = json.loads(body)
                except (UnicodeError, json.JSONDecodeError):
                    self.send_error(400)
                    return
                if not isinstance(payload, dict):
                    self.send_error(400)
                    return

            connection = connection_factory(target_ip, 8791, timeout=10)
            try:
                connection.request(method, path, body=body if method == "POST" else None,
                                   headers={"Content-Type": "application/json"})
                response = connection.getresponse()
                payload = response.read(MAX_RESPONSE_BYTES + 1)
                if len(payload) > MAX_RESPONSE_BYTES:
                    self.send_error(502)
                    return
                self.send_response(response.status)
                self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)
            except (OSError, http.client.HTTPException):
                self.send_error(502)
            finally:
                connection.close()
                self.close_connection = True

        def do_GET(self) -> None:  # noqa: N802
            self._forward("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._forward("POST")

        def do_CONNECT(self) -> None:  # noqa: N802
            if not self._require_authorization():
                return
            self.send_error(405)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.timeout = 0.5
    return server


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--broker-id", required=True)
    parser.add_argument("--target-ip", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--auth-stdin", action="store_true", required=True)
    args = parser.parse_args()
    raw_token = sys.stdin.buffer.read(128)
    try:
        access_token = raw_token.decode("ascii")
    except UnicodeDecodeError as exc:
        raise SystemExit("broker credential is invalid") from exc
    server = make_server(args.target_ip, args.port, access_token)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
