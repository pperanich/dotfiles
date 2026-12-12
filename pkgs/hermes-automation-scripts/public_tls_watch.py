#!/usr/bin/env python3
"""Zero-token weekly TLS certificate expiry watcher for public homelab domains."""

from __future__ import annotations

import datetime
import os
import socket
import ssl
from typing import Any

DEFAULT_HOSTS = [
    "prestonperanich.com:443",
    "vault.prestonperanich.com:443",
    "hs.prestonperanich.com:9443",
    "feedme.kitchen:443",
    "glitchtip.feedme.kitchen:443",
]


def parse_host_port(spec: str) -> tuple[str, int]:
    if ":" in spec:
        host, port_s = spec.rsplit(":", 1)
        return host.strip(), int(port_s)
    return spec.strip(), 443


def probe_cert_days(host: str, port: int, timeout: float = 10.0, now: datetime.datetime | None = None) -> float:
    ctx = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as ssock:
            cert = ssock.getpeercert()
    if not cert or "notAfter" not in cert:
        raise RuntimeError("certificate missing notAfter")
    exp = datetime.datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(
        tzinfo=datetime.timezone.utc
    )
    ref_now = now or datetime.datetime.now(datetime.timezone.utc)
    return (exp - ref_now).total_seconds() / 86400.0


def run_tls_watch(
    specs: list[str],
    warn_days: float = 21.0,
    prober=probe_cert_days,
) -> str:
    issues: list[str] = []
    for spec in specs:
        host, port = parse_host_port(spec)
        try:
            days = prober(host, port)
            if days < warn_days:
                issues.append(f"- **{host}:{port}**: expires in `{days:.1f}` days (< {warn_days:.0f}d)")
        except Exception as exc:
            issues.append(f"- **{host}:{port}**: TLS check failed ({exc})")
    if not issues:
        return ""
    return "### Public TLS Certificate Warning\n\n" + "\n".join(issues)


def main() -> int:
    raw = os.environ.get("HERMES_TLS_CHECK_HOSTS", "").strip()
    specs = [s.strip() for s in raw.split(",") if s.strip()] if raw else DEFAULT_HOSTS
    warn_days = float(os.environ.get("HERMES_TLS_WARN_DAYS", "21"))
    out = run_tls_watch(specs, warn_days=warn_days)
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
