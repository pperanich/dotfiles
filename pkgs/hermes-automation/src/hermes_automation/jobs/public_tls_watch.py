"""Zero-token weekly TLS certificate expiry watcher for public homelab domains."""

from __future__ import annotations

import argparse
import datetime
import socket
import ssl
from collections.abc import Callable, Sequence

from hermes_automation.config import env_csv, env_float

DEFAULT_HOSTS = (
    "prestonperanich.com:443",
    "vault.prestonperanich.com:443",
    "hs.prestonperanich.com:9443",
    "feedme.kitchen:443",
    "glitchtip.feedme.kitchen:443",
)


def parse_host_port(spec: str) -> tuple[str, int]:
    cleaned = spec.strip()
    if cleaned.startswith("[") and "]:" in cleaned:
        host, port_s = cleaned[1:].rsplit("]:", 1)
        port = int(port_s)
    elif ":" in cleaned:
        host, port_s = cleaned.rsplit(":", 1)
        port = int(port_s)
    else:
        host, port = cleaned, 443
    host = host.strip()
    if not host or not (1 <= port <= 65535):
        raise ValueError(f"invalid host:port spec: {spec!r}")
    return host, port


def probe_cert_days(
    host: str,
    port: int,
    *,
    timeout: float = 10.0,
    now: datetime.datetime | None = None,
) -> float:
    ctx = ssl.create_default_context()
    with (
        socket.create_connection((host, port), timeout=timeout) as sock,
        ctx.wrap_socket(sock, server_hostname=host) as ssock,
    ):
        cert = ssock.getpeercert()
    if not cert or "notAfter" not in cert:
        raise RuntimeError("certificate missing notAfter")
    exp = datetime.datetime.strptime(str(cert["notAfter"]), "%b %d %H:%M:%S %Y %Z").replace(
        tzinfo=datetime.UTC
    )
    ref_now = now or datetime.datetime.now(datetime.UTC)
    return (exp - ref_now).total_seconds() / 86400.0


def run_tls_watch(
    specs: Sequence[str],
    *,
    warn_days: float = 21.0,
    prober: Callable[[str, int], float] = probe_cert_days,
) -> str:
    issues: list[str] = []
    for spec in specs:
        try:
            host, port = parse_host_port(spec)
            days = prober(host, port)
            if days < warn_days:
                issues.append(f"- **{host}:{port}**: expires in `{days:.1f}` days (< {warn_days:.0f}d)")
        except Exception as exc:
            issues.append(f"- **{spec}**: TLS check failed ({exc})")
    if not issues:
        return ""
    return "### Public TLS Certificate Warning\n\n" + "\n".join(issues)


def _build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="public-tls-watch",
        description="Alert when any configured public TLS certificate approaches expiry.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    _build_parser().parse_args(argv)
    specs = env_csv("HERMES_TLS_CHECK_HOSTS", DEFAULT_HOSTS)
    warn_days = env_float("HERMES_TLS_WARN_DAYS", 21.0)
    out = run_tls_watch(specs, warn_days=warn_days)
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
