"""HMAC-V2 webhook signing, secret reading, and shared HTTP/address helpers."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def sign_v2(secret: str, body: bytes, timestamp: int | None = None) -> tuple[str, str]:
    """Compute Hermes ``X-Webhook-Timestamp`` and hex ``X-Webhook-Signature-V2``."""
    ts = str(int(time.time()) if timestamp is None else int(timestamp))
    signed = ts.encode("utf-8") + b"." + body
    sig = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return ts, sig


def read_secret(secret_file: str | Path) -> str:
    return Path(secret_file).read_text(encoding="utf-8").strip()


def post_signed_webhook(
    target_url: str,
    secret_file: str | Path,
    event_type: str,
    body: bytes,
    *,
    timeout: float = 15.0,
) -> tuple[int, bytes]:
    """POST *body* to *target_url* with Hermes V2 HMAC headers."""
    secret = read_secret(secret_file)
    ts, sig = sign_v2(secret, body)
    req = urllib.request.Request(
        target_url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Webhook-Timestamp": ts,
            "X-Webhook-Signature-V2": sig,
            "X-Webhook-Event": event_type,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def http_get_json(url: str, headers: dict[str, str], *, timeout: float = 15.0) -> Any:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_host_port(spec: str) -> tuple[str, int]:
    host, _, port_str = spec.rpartition(":")
    if not host or not port_str:
        raise ValueError(f"Expected host:port, got {spec!r}")
    return host.strip("[]"), int(port_str)


def expand_listen_specs(specs: Sequence[str] | None, default: str) -> list[tuple[str, int]]:
    items = list(specs) if specs else [default]
    result: list[tuple[str, int]] = []
    for item in items:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned:
                result.append(parse_host_port(cleaned))
    return result
