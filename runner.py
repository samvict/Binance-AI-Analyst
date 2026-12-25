#!/usr/bin/env python3
"""External watchdog that dispatches the GitHub market scan when Actions scheduling is stale.

This process runs on a small always-on host. It does not access Binance APIs,
hold Binance credentials, or perform market analysis; GitHub Actions does that.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API_ROOT = "https://api.github.com"
DEFAULT_REPOSITORY = "samvict/Binance-AI-Analyst"
DEFAULT_WORKFLOW = "market-scan.yml"
DEFAULT_BRANCH = "main"
CHECK_INTERVAL_SECONDS = 60
MAX_SCAN_AGE_SECONDS = 480
REQUEST_TIMEOUT_SECONDS = 20


def parse_github_time(value: str) -> float:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def should_dispatch(runs: list[dict], now_epoch: float,
                    max_age_seconds: int = MAX_SCAN_AGE_SECONDS,
                    branch: str = DEFAULT_BRANCH) -> tuple[bool, str]:
    """Return whether a recovery dispatch is needed, using only main-branch runs."""
    main_runs = [run for run in runs if run.get("head_branch") == branch]
    if any(run.get("status") in ("queued", "in_progress") for run in main_runs):
        return False, "A main-branch market scan is already queued or running."

    if not main_runs:
        return True, "No main-branch market scan was found."

    latest = max(main_runs, key=lambda run: parse_github_time(run["created_at"]))
    age = max(0, int(now_epoch - parse_github_time(latest["created_at"])))
    if age < max_age_seconds:
        return False, f"Latest main-branch scan is recent ({age}s old)."
    return True, f"Latest main-branch scan is stale ({age}s old)."


class GitHubActionsDispatcher:
    def __init__(self, token: str, repository: str = DEFAULT_REPOSITORY,
                 workflow: str = DEFAULT_WORKFLOW, branch: str = DEFAULT_BRANCH):
        if not token:
            raise ValueError("GITHUB_TOKEN is required")
        self.token = token
        self.repository = repository
        self.workflow = workflow
        self.branch = branch
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Binance-AI-Analyst-External-Scheduler/1.0",
        }

    def _request(self, method: str, url: str, payload: dict | None = None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = dict(self.headers)
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            body = response.read()
            return json.loads(body.decode("utf-8")) if body else None

    def recent_runs(self) -> list[dict]:
        url = (
            f"{API_ROOT}/repos/{self.repository}/actions/workflows/"
            f"{self.workflow}/runs?per_page=100"
        )
        payload = self._request("GET", url)
        return payload.get("workflow_runs", []) if isinstance(payload, dict) else []

    def dispatch(self) -> None:
        url = (
            f"{API_ROOT}/repos/{self.repository}/actions/workflows/"
            f"{self.workflow}/dispatches"
        )
        self._request("POST", url, {"ref": self.branch})


def run_once(dispatcher: GitHubActionsDispatcher, now_epoch: float | None = None) -> str:
    runs = dispatcher.recent_runs()
    now_epoch = time.time() if now_epoch is None else now_epoch
    dispatch_needed, reason = should_dispatch(runs, now_epoch, branch=dispatcher.branch)
    if not dispatch_needed:
        return reason
    dispatcher.dispatch()
    return reason + " Recovery workflow_dispatch accepted by GitHub."


def main() -> None:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repository = os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPOSITORY).strip()
    workflow = os.environ.get("GITHUB_WORKFLOW_FILE", DEFAULT_WORKFLOW).strip()
    branch = os.environ.get("GITHUB_BRANCH", DEFAULT_BRANCH).strip()
    interval = int(os.environ.get("CHECK_INTERVAL_SECONDS", CHECK_INTERVAL_SECONDS))
    max_age = int(os.environ.get("MAX_SCAN_AGE_SECONDS", MAX_SCAN_AGE_SECONDS))
    if interval < 30 or max_age < interval:
        raise ValueError("CHECK_INTERVAL_SECONDS must be >=30 and MAX_SCAN_AGE_SECONDS >= interval")

    dispatcher = GitHubActionsDispatcher(token, repository, workflow, branch)
    print(
        f"External scan watchdog started for {repository}/{workflow} "
        f"on {branch}; check every {interval}s; stale after {max_age}s.",
        flush=True,
    )
    while True:
        try:
            runs = dispatcher.recent_runs()
            needed, reason = should_dispatch(runs, time.time(), max_age, branch)
            if needed:
                dispatcher.dispatch()
                print(reason + " Recovery workflow_dispatch accepted.", flush=True)
            else:
                print(reason, flush=True)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError) as exc:
            print(f"GitHub watchdog check failed: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    main()
