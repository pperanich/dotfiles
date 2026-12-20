"""Post-reboot launchd domain, service, and HTTP reachability verifier for Hermes hosts."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.relay.signing import post_signed_webhook

_LAUNCHD_STATE_RE = re.compile(r"state\s*=\s*(\S+)")
_LAUNCHD_EXIT_RE = re.compile(r"last exit code\s*=\s*(-?\d+)")
_BOOTTIME_RE = re.compile(r"sec\s*=\s*(\d+)")


def get_uptime_seconds() -> float | None:
    """Return seconds since boot on macOS or Linux, or ``None`` if unavailable."""
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["sysctl", "-n", "kern.boottime"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                m = _BOOTTIME_RE.search(proc.stdout)
                if m:
                    return max(0.0, time.time() - float(m.group(1)))
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        return None
    try:
        raw = Path("/proc/uptime").read_text(encoding="utf-8").strip()
        return float(raw.split()[0])
    except (OSError, ValueError, IndexError):
        return None


def check_launchd_domain(domain: str) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["launchctl", "print", domain],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if proc.returncode == 0:
        return True, "loaded"
    detail = (proc.stderr or proc.stdout).strip()[:200] or f"exit {proc.returncode}"
    return False, detail


def check_launchd_service(spec: str) -> dict[str, Any]:
    target = spec if "/" in spec else f"system/{spec}"
    try:
        proc = subprocess.run(
            ["launchctl", "print", target],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"service": spec, "ok": False, "state": "error", "detail": str(exc)}
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[:200] or "not loaded"
        return {"service": spec, "ok": False, "state": "missing", "detail": detail}
    out = proc.stdout
    st_match = _LAUNCHD_STATE_RE.search(out)
    state = st_match.group(1) if st_match else "unknown"
    ex_match = _LAUNCHD_EXIT_RE.search(out)
    last_exit = int(ex_match.group(1)) if ex_match else None
    ok = state == "running" or (last_exit == 0)
    detail = f"state={state}" + (f", last_exit={last_exit}" if last_exit is not None else "")
    return {"service": spec, "ok": ok, "state": state, "last_exit": last_exit, "detail": detail}


def check_http_endpoint(url: str, *, timeout: float = 5.0) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "hermes-boot-verify/1.0"})
    ctx = ssl.create_default_context() if url.lower().startswith("https://") else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status = int(resp.status)
            return {"url": url, "status": status, "ok": status < 500}
    except urllib.error.HTTPError as err:
        # 401/403/404 confirms the server and TLS proxy are up and responding.
        status = int(err.code)
        return {"url": url, "status": status, "ok": status < 500}
    except (OSError, urllib.error.URLError) as exc:
        return {"url": url, "status": None, "ok": False, "error": str(exc)}


def collect_boot_verify(
    host_label: str,
    *,
    launchd_domains: Sequence[str] = (),
    launchd_services: Sequence[str] = (),
    http_urls: Sequence[str] = (),
    retries: int = 3,
    retry_interval: float = 20.0,
    domain_checker: Callable[[str], tuple[bool, str]] = check_launchd_domain,
    service_checker: Callable[[str], dict[str, Any]] = check_launchd_service,
    http_checker: Callable[[str], dict[str, Any]] = check_http_endpoint,
    uptime_fn: Callable[[], float | None] = get_uptime_seconds,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Run domain, service, and HTTP checks with bounded retries for post-reboot settle."""
    max_attempts = max(1, int(retries))
    domain_reports: list[dict[str, Any]] = []
    service_reports: list[dict[str, Any]] = []
    http_reports: list[dict[str, Any]] = []
    problems: list[str] = []
    attempt = 1

    for attempt in range(1, max_attempts + 1):
        domain_reports = []
        service_reports = []
        http_reports = []
        problems = []

        for domain in launchd_domains:
            ok, detail = domain_checker(domain)
            domain_reports.append({"domain": domain, "ok": ok, "detail": detail})
            if not ok:
                problems.append(f"domain {domain}: {detail}")

        for svc in launchd_services:
            res = service_checker(svc)
            service_reports.append(res)
            if not res.get("ok"):
                problems.append(f"service {svc}: {res.get('detail') or res.get('state') or 'unhealthy'}")

        for url in http_urls:
            res = http_checker(url)
            http_reports.append(res)
            if not res.get("ok"):
                err = res.get("error") or f"HTTP {res.get('status')}"
                problems.append(f"http {url}: {err}")

        if not problems:
            break
        if attempt < max_attempts and retry_interval > 0:
            sleep_fn(retry_interval)

    ref_now = time.time() if now_ts is None else now_ts
    uptime = uptime_fn()
    return {
        "event": "boot_verify",
        "host": host_label,
        "ok": len(problems) == 0,
        "checked_at": datetime.datetime.fromtimestamp(ref_now, tz=datetime.UTC).isoformat(),
        "uptime_seconds": round(uptime, 1) if uptime is not None else None,
        "attempts": attempt,
        "domains": domain_reports,
        "services": service_reports,
        "http": http_reports,
        "problems": problems,
    }


def _write_receipt(path_str: str, report: dict[str, Any]) -> None:
    target = Path(path_str)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)


def run_boot_verify(args: argparse.Namespace) -> int:
    uptime = get_uptime_seconds()
    if args.delay_seconds > 0 and uptime is not None and uptime < args.delay_seconds:
        wait_for = max(0.0, float(args.delay_seconds) - uptime)
        if wait_for > 0:
            time.sleep(wait_for)

    report = collect_boot_verify(
        host_label=args.host_label,
        launchd_domains=args.launchd_domain or [],
        launchd_services=args.launchd_service or [],
        http_urls=args.http_url or [],
        retries=args.retries,
        retry_interval=args.retry_interval,
    )
    if args.output_file:
        try:
            _write_receipt(args.output_file, report)
        except OSError as exc:
            sys.stderr.write(f"[boot-verify] failed writing receipt {args.output_file}: {exc}\n")
    if report["ok"] and not args.always_send:
        return 0
    encoded = json.dumps(report).encode("utf-8")
    status, resp = post_signed_webhook(args.target_url, args.secret_file, "boot_verify", encoded)
    if not (200 <= status < 300):
        sys.stderr.write(f"[boot-verify] webhook POST failed: HTTP {status} {resp!r}\n")
        return 1
    return 0
