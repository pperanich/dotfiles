"""Stdlib mTLS HTTP runner executed inside `git-broker exec` to queue a Gitea dev squash-merge."""

from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import urllib.error
import urllib.request


def _build_ssl_context() -> ssl.SSLContext:
    ca_file = os.environ.get("GIT_BROKER_TLS_CA", "").strip()
    cert_file = os.environ.get("GIT_BROKER_TLS_CERT", "").strip()
    key_file = os.environ.get("GIT_BROKER_TLS_KEY", "").strip()
    ctx = ssl.create_default_context(cafile=ca_file or None)
    # Python 3.13+ enables VERIFY_X509_STRICT, rejecting private mTLS certs without AKI.
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    if cert_file and key_file:
        ctx.load_cert_chain(certfile=cert_file, keyfile=key_file)
    return ctx


def run_merge(repo: str, pr_number: int, head_sha: str, title: str | None = None, message: str | None = None) -> dict:
    proxy_url = os.environ.get("GIT_BROKER_GITEA_PROXY_URL", "").strip().rstrip("/")
    token = os.environ.get("GIT_BROKER_TOKEN", "").strip()
    if not proxy_url or not token:
        return {"ok": False, "status": "error", "error": "GIT_BROKER_GITEA_PROXY_URL or GIT_BROKER_TOKEN missing"}

    url = f"{proxy_url}/api/v1/repos/{repo}/pulls/{pr_number}/merge"
    payload: dict[str, object] = {
        "Do": "squash",
        "head_commit_id": head_sha,
        "merge_when_checks_succeed": True,
        "delete_branch_after_merge": True,
        "force_merge": False,
    }
    if title:
        payload["MergeTitleField"] = title.strip()
    if message:
        payload["MergeMessageField"] = message.strip()

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"token {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    ctx = _build_ssl_context()
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
            code = int(resp.status)
            raw = resp.read(8192).decode("utf-8", errors="replace").strip()
            status = "merged" if code == 200 else "queued_for_ci" if code == 201 else "accepted"
            return {"ok": True, "status": status, "http_status": code, "repo": repo, "pr_number": pr_number, "head_sha": head_sha, "detail": raw[:400]}
    except urllib.error.HTTPError as exc:
        err_body = exc.read(8192).decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "status": "rejected",
            "http_status": int(exc.code),
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": err_body[:500] or f"HTTP {exc.code}",
        }
    except Exception as exc:
        return {"ok": False, "status": "error", "repo": repo, "pr_number": pr_number, "head_sha": head_sha, "error": str(exc)[:500]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Queue a broker-guarded Gitea integration branch merge.")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--title", default=None)
    parser.add_argument("--message", default=None)
    args = parser.parse_args(argv)
    result = run_merge(args.repo, args.pr, args.head_sha, title=args.title, message=args.message)
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
