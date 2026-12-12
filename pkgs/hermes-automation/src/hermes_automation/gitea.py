"""mTLS Gitea REST client and short-lived git-broker lease execution."""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any


class GiteaBrokerError(RuntimeError):
    """Raised when a git-broker lease or Gitea proxy request fails."""


def build_mtls_context(
    cafile: str | None = None,
    certfile: str | None = None,
    keyfile: str | None = None,
) -> ssl.SSLContext:
    """Create an mTLS SSLContext tolerating custom CAs without Authority Key Identifier."""
    ctx = ssl.create_default_context(cafile=cafile)
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    if certfile and keyfile:
        ctx.load_cert_chain(certfile=certfile, keyfile=keyfile)
    return ctx


@dataclass(frozen=True, slots=True)
class GiteaBrokerClient:
    """HTTP client talking to Gitea through an active git-broker mTLS lease."""

    proxy_url: str
    token: str
    ssl_context: ssl.SSLContext

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GiteaBrokerClient:
        source = os.environ if env is None else env
        return cls(
            proxy_url=source["GIT_BROKER_GITEA_PROXY_URL"].rstrip("/"),
            token=source["GIT_BROKER_TOKEN"],
            ssl_context=build_mtls_context(
                cafile=source["GIT_BROKER_TLS_CA"],
                certfile=source["GIT_BROKER_TLS_CERT"],
                keyfile=source["GIT_BROKER_TLS_KEY"],
            ),
        )

    def _url(self, api_path: str) -> str:
        if api_path.startswith(("http://", "https://")):
            return api_path
        suffix = api_path if api_path.startswith("/") else f"/{api_path}"
        return f"{self.proxy_url}{suffix}"

    def _headers(
        self, *, accept: str = "application/json", content_type: str | None = None
    ) -> dict[str, str]:
        headers = {
            "Authorization": f"token {self.token}",
            "Accept": accept,
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def get_text(self, api_path: str, *, accept: str = "application/json", timeout: float = 20.0) -> str:
        req = urllib.request.Request(self._url(api_path), headers=self._headers(accept=accept))
        with urllib.request.urlopen(req, context=self.ssl_context, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")

    def get_json(self, api_path: str, *, timeout: float = 20.0) -> Any:
        return json.loads(self.get_text(api_path, accept="application/json", timeout=timeout))

    def post_json(self, api_path: str, payload: dict[str, Any], *, timeout: float = 20.0) -> Any:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self._url(api_path),
            data=body,
            method="POST",
            headers=self._headers(accept="application/json", content_type="application/json"),
        )
        with urllib.request.urlopen(req, context=self.ssl_context, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}


def broker_exec(
    repo: str,
    perms: str,
    reason: str,
    module: str,
    sub_args: Sequence[str],
    *,
    ttl: str = "2m",
    stdin_data: str | None = None,
    timeout: int = 60,
) -> str:
    """Invoke ``python -m <module> <sub_args>`` inside a short-lived git-broker Gitea lease."""
    cmd = [
        "git-broker",
        "exec",
        "--forge",
        "gitea",
        "--repo",
        repo,
        "--perm",
        perms,
        "--ttl",
        ttl,
        "--reason",
        reason,
        "--",
        sys.executable,
        "-m",
        module,
        *sub_args,
    ]
    proc = subprocess.run(
        cmd,
        input=stdin_data,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise GiteaBrokerError(f"git-broker exit {proc.returncode}: {detail}")
    return proc.stdout


def broker_exec_json(
    repo: str,
    perms: str,
    reason: str,
    module: str,
    sub_args: Sequence[str],
    *,
    ttl: str = "2m",
    stdin_data: str | None = None,
    timeout: int = 60,
) -> Any:
    raw = broker_exec(
        repo,
        perms,
        reason,
        module,
        sub_args,
        ttl=ttl,
        stdin_data=stdin_data,
        timeout=timeout,
    )
    return json.loads(raw)


def run_broker_subcommand(action: Callable[[], Any]) -> int:
    """Run a broker-inner subcommand, emitting JSON on stdout or a clean error on stderr."""
    try:
        print(json.dumps(action()))
        return 0
    except (KeyError, OSError, urllib.error.URLError, json.JSONDecodeError, GiteaBrokerError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
