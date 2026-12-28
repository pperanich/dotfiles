"""Direct Gitea REST client using HERMES_GITEA_URL and a file-backed PAT."""

from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class GiteaError(RuntimeError):
    """Raised when Gitea credentials are missing or a Gitea API request fails."""


def load_gitea_token(env: Mapping[str, str] | None = None) -> str:
    """Load the Gitea personal access token from HERMES_GITEA_TOKEN_FILE or HERMES_GITEA_TOKEN."""
    source = os.environ if env is None else env
    token_file = source.get("HERMES_GITEA_TOKEN_FILE", "").strip()
    if token_file:
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise GiteaError(f"failed to read HERMES_GITEA_TOKEN_FILE ({token_file}): {exc}") from exc
        if token:
            return token
        raise GiteaError(f"HERMES_GITEA_TOKEN_FILE ({token_file}) is empty")

    token = source.get("HERMES_GITEA_TOKEN", "").strip()
    if token:
        return token
    raise GiteaError("HERMES_GITEA_TOKEN_FILE or HERMES_GITEA_TOKEN is not set")


@dataclass(frozen=True, slots=True)
class GiteaClient:
    """HTTP client talking directly to Gitea over HTTPS with a scoped PAT."""

    base_url: str
    token: str
    ssl_context: ssl.SSLContext | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GiteaClient:
        source = os.environ if env is None else env
        base_url = source.get("HERMES_GITEA_URL", "").strip().rstrip("/")
        if not base_url:
            raise GiteaError("HERMES_GITEA_URL is not set")
        return cls(
            base_url=base_url,
            token=load_gitea_token(source),
            ssl_context=ssl.create_default_context(),
        )

    def _url(self, api_path: str) -> str:
        if api_path.startswith(("http://", "https://")):
            return api_path
        suffix = api_path if api_path.startswith("/") else f"/{api_path}"
        return f"{self.base_url}{suffix}"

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
        try:
            with urllib.request.urlopen(req, context=self.ssl_context, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace").strip()
            raise GiteaError(f"Gitea HTTP {exc.code} on {api_path}: {detail or exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise GiteaError(f"Gitea request failed on {api_path}: {exc.reason}") from exc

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
        try:
            with urllib.request.urlopen(req, context=self.ssl_context, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace").strip()
            raise GiteaError(f"Gitea HTTP {exc.code} on {api_path}: {detail or exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise GiteaError(f"Gitea request failed on {api_path}: {exc.reason}") from exc

    def post_empty(self, api_path: str, *, timeout: float = 30.0) -> Any:
        req = urllib.request.Request(
            self._url(api_path),
            data=b"",
            method="POST",
            headers=self._headers(accept="application/json"),
        )
        try:
            with urllib.request.urlopen(req, context=self.ssl_context, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace").strip()
            raise GiteaError(f"Gitea HTTP {exc.code} on {api_path}: {detail or exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise GiteaError(f"Gitea request failed on {api_path}: {exc.reason}") from exc

    def delete(self, api_path: str, *, ignore_not_found: bool = False, timeout: float = 20.0) -> int:
        req = urllib.request.Request(
            self._url(api_path),
            method="DELETE",
            headers=self._headers(accept="application/json"),
        )
        try:
            with urllib.request.urlopen(req, context=self.ssl_context, timeout=timeout) as resp:
                return int(resp.status)
        except urllib.error.HTTPError as exc:
            if ignore_not_found and int(exc.code) == 404:
                return 404
            detail = exc.read(4096).decode("utf-8", errors="replace").strip()
            raise GiteaError(f"Gitea HTTP {exc.code} on {api_path}: {detail or exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise GiteaError(f"Gitea request failed on {api_path}: {exc.reason}") from exc
