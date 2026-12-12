"""Loopback HTTP bridge signing Alertmanager webhooks with Hermes HMAC-V2."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from hermes_automation.relay.signing import parse_host_port, post_signed_webhook

MAX_ALERTMANAGER_BYTES = 512 * 1024


def make_alertmanager_handler(
    target_url: str,
    secret_file: str,
    *,
    max_bytes: int = MAX_ALERTMANAGER_BYTES,
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            sys.stderr.write(f"[alertmanager-bridge] {format % args}\n")

        def do_GET(self) -> None:
            if self.path == "/health":
                payload = b'{"status":"ok"}\n'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_error(404)

        def do_POST(self) -> None:
            if self.path != "/alertmanager":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400, "Invalid Content-Length")
                return
            if length <= 0:
                self.send_error(400, "Empty body")
                return
            if length > max_bytes:
                self.send_error(413, "Payload too large")
                return
            body = self.rfile.read(length)
            if len(body) > max_bytes:
                self.send_error(413, "Payload too large")
                return
            try:
                status, resp_body = post_signed_webhook(target_url, secret_file, "alertmanager", body)
            except (OSError, urllib.error.URLError) as exc:
                msg = json.dumps({"error": str(exc)}).encode("utf-8")
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
                return
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)

    return Handler


def run_alertmanager_bridge(args: argparse.Namespace) -> int:
    host, port = parse_host_port(args.listen)
    handler = make_alertmanager_handler(args.target_url, args.secret_file)
    server = ThreadingHTTPServer((host, port), handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
