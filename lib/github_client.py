"""GitHub REST client with rate-limit handling."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import requests

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

OWNER = "PostHog"
REPO = "posthog"
BASE = "https://api.github.com"


def resolve_token(token: str | None = None) -> str | None:
    return (
        token
        or os.environ.get("GITHUB_TOKEN")
        or os.environ.get("GH_TOKEN")
        or os.environ.get("GITHUB_PAT")
    )


class GitHubClient:
    def __init__(self, token: str | None = None, *, require_auth: bool = False):
        self.token = resolve_token(token)
        if require_auth and not self.token:
            raise SystemExit(
                "GitHub PAT required. Set GITHUB_TOKEN in .env or the environment "
                "(see .env.example)."
            )
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
        )
        if self.token:
            self.session.headers["Authorization"] = f"Bearer {self.token}"

    def check_auth(self) -> dict:
        """Return /rate_limit payload; confirms PAT works."""
        return self.get("/rate_limit")

    def get(self, path: str, params: dict | None = None) -> Any:
        """ Get a single item from the GitHub API. """
        url = path if path.startswith("http") else f"{BASE}{path}"
        for attempt in range(8):
            r = self.session.get(url, params=params, timeout=60)
            if r.status_code == 403 and "rate limit" in (r.text or "").lower():
                reset = int(r.headers.get("X-RateLimit-Reset", 0))
                wait = max(reset - int(time.time()) + 1, 2**attempt)
                time.sleep(min(wait, 120))
                continue
            if r.status_code in (403, 429) and attempt < 7:
                time.sleep(2**attempt)
                continue
            r.raise_for_status()
            return r.json()
        r.raise_for_status()
        return None

    def get_paginated(self, path: str, params: dict | None = None) -> list:
        """ Get a paginated list from the GitHub API. """
        params = dict(params or {})
        params.setdefault("per_page", 100)
        results = []
        page = 1
        while True:
            params["page"] = page
            url = path if path.startswith("http") else f"{BASE}{path}"
            for attempt in range(8):
                r = self.session.get(url, params=params, timeout=60)
                if r.status_code == 403 and "rate limit" in (r.text or "").lower():
                    reset = int(r.headers.get("X-RateLimit-Reset", 0))
                    time.sleep(max(reset - int(time.time()) + 1, 5))
                    continue
                if r.status_code in (403, 429) and attempt < 7:
                    time.sleep(2**attempt)
                    continue
                r.raise_for_status()
                break
            batch = r.json()
            if not batch:
                break
            results.extend(batch)
            if len(batch) < params["per_page"]:
                break
            page += 1
            time.sleep(0.2)
        return results
