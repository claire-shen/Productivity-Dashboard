"""Fetch PostHog PR data with resumable disk cache."""

from __future__ import annotations

import argparse
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from typing import Any

from lib.bots import is_bot
from lib.cache import (
    ISSUES_DIR,
    MANIFEST_PATH,
    SEARCH_DIR,
    ensure_dirs,
    has_cached,
    load_fetch_state,
    mark_pr_complete,
    mark_pr_failed,
    pr_path,
    read_json,
    save_fetch_state,
    write_json,
)
from lib.github_client import OWNER, REPO, GitHubClient
from lib.metrics import extract_issue_refs

WINDOW_DAYS = 90
WORKERS = 8


def date_shards(start: date, end: date, step_days: int = 7) -> list[tuple[str, str]]:
    """ Generate date shards for a given date range with a given step size.
    
    Example: date_shards(date(2026, 1, 1), date(2026, 1, 14)) -> [('2026-01-01', '2026-01-07'), ('2026-01-08', '2026-01-14')]   
    """
    shards = []
    cur = start
    while cur <= end:
        shard_end = min(cur + timedelta(days=step_days - 1), end)
        shards.append((cur.isoformat(), shard_end.isoformat()))
        cur = shard_end + timedelta(days=1)
    return shards


def search_shard(client: GitHubClient, start: str, end: str) -> list[dict]:
    """ Search for PRs in a given date range. """

    q = f"repo:{OWNER}/{REPO} is:pr is:merged merged:{start}..{end}"
    items = []
    page = 1
    while True:
        data = client.get(
            "/search/issues",
            params={"q": q, "per_page": 100, "page": page, "sort": "updated", "order": "desc"},
        )
        batch = data.get("items", [])
        if not batch:
            break
        items.extend(batch)
        if len(batch) < 100:
            break
        page += 1
        if page > 10:
            break
    return items


def pr_meta_from_search(item: dict) -> dict:
    """ Extract PR metadata from a GitHub search item. """
    
    user = item.get("user") or {}
    pr = item.get("pull_request") or {}
    return {
        "number": item["number"],
        "title": item.get("title"),
        "body": item.get("body") or "",
        "html_url": item.get("html_url"),
        "created_at": item.get("created_at"),
        "closed_at": item.get("closed_at"),
        "merged_at": pr.get("merged_at") or item.get("closed_at"),
        "author_login": user.get("login"),
        "author_type": user.get("type"),
    }


def run_search(client: GitHubClient, window_end: date) -> dict:
    """ Search for PRs in a given date range and save the results to a file. """
    
    ensure_dirs()
    window_start = window_end - timedelta(days=WINDOW_DAYS - 1)
    all_prs: dict[int, dict] = {}

    for start, end in date_shards(window_start, window_end):
        shard_file = SEARCH_DIR / f"{start}_{end}.json"
        if has_cached(shard_file):
            cached = read_json(shard_file) or []
        else:
            cached = search_shard(client, start, end)
            write_json(shard_file, cached)
        for item in cached:
            n = item["number"]
            if n not in all_prs:
                all_prs[n] = pr_meta_from_search(item)

    manifest = {
        "repo": f"{OWNER}/{REPO}",
        "window_days": WINDOW_DAYS,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "fetched_at": datetime.utcnow().isoformat() + "Z",
        "pr_numbers": sorted(all_prs.keys()),
        "prs": all_prs,
    }
    write_json(MANIFEST_PATH, manifest)
    print(f"Search complete: {len(all_prs)} merged PRs")
    return manifest


def enrich_one(client: GitHubClient, number: int, meta: dict, state: dict) -> bool:
    """ Enrich a single PR with additional data. """
    
    meta_path = pr_path(number, "meta.json")
    files_path = pr_path(number, "files.json")
    reviews_path = pr_path(number, "reviews.json")
    commits_path = pr_path(number, "commits.json")

    if not has_cached(meta_path):
        write_json(meta_path, meta)

    try:
        if not has_cached(files_path):
            files = client.get_paginated(f"/repos/{OWNER}/{REPO}/pulls/{number}/files")
            write_json(files_path, files)

        if not has_cached(reviews_path):
            reviews = client.get_paginated(f"/repos/{OWNER}/{REPO}/pulls/{number}/reviews")
            write_json(reviews_path, reviews)

        if not has_cached(commits_path):
            commits = client.get_paginated(f"/repos/{OWNER}/{REPO}/pulls/{number}/commits")
            write_json(commits_path, commits)

        for ref in extract_issue_refs(meta.get("body") or ""):
            issue_path = ISSUES_DIR / f"{ref}.json"
            if not has_cached(issue_path):
                try:
                    issue = client.get(f"/repos/{OWNER}/{REPO}/issues/{ref}")
                    write_json(issue_path, issue)
                except Exception:
                    pass

        mark_pr_complete(number, state)
        return True
    except Exception as e:
        mark_pr_failed(number, str(e), state)
        return False


def run_enrich(client: GitHubClient, limit: int | None = None) -> None:
    """ Enrich all PRs in the manifest. """
    
    manifest = read_json(MANIFEST_PATH)
    if not manifest:
        raise SystemExit("Run --search-only first to build manifest.json")

    ensure_dirs()
    state = load_fetch_state()
    prs = manifest["prs"]
    numbers = manifest["pr_numbers"]
    if limit:

        def merged_key(n: int) -> str:
            m = prs.get(str(n)) or prs.get(n) or {}
            return m.get("merged_at") or ""

        numbers = sorted(numbers, key=merged_key, reverse=True)[:limit]

    pending = [
        n
        for n in numbers
        if not (
            has_cached(pr_path(n, "files.json"))
            and has_cached(pr_path(n, "reviews.json"))
            and has_cached(pr_path(n, "commits.json"))
        )
    ]
    print(f"Enriching {len(pending)} / {len(numbers)} PRs ({WORKERS} workers)")

    done = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        def get_meta(n: int) -> dict:
            return prs.get(str(n)) or prs.get(n) or {"number": n}

        futures = {
            pool.submit(enrich_one, client, n, get_meta(n), state): n for n in pending
        }
        for fut in as_completed(futures):
            n = futures[fut]
            try:
                fut.result()
            except Exception as e:
                mark_pr_failed(n, str(e), state)
            done += 1
            if done % 50 == 0:
                state["updated_at"] = datetime.utcnow().isoformat() + "Z"
                save_fetch_state(state)
                print(f"  {done}/{len(pending)} enriched")

    state["updated_at"] = datetime.utcnow().isoformat() + "Z"
    save_fetch_state(state)
    print("Enrich complete")


def bootstrap_meta(manifest: dict) -> None:
    """Write meta.json for every PR from manifest (instant, no API)."""
    prs = manifest.get("prs", {})
    for n in manifest["pr_numbers"]:
        path = pr_path(n, "meta.json")
        if has_cached(path):
            continue
        meta = prs.get(str(n)) or prs.get(n)
        if meta:
            write_json(path, meta)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--search-only", action="store_true")
    parser.add_argument("--enrich", action="store_true")
    parser.add_argument("--bootstrap-meta", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--end-date", type=str, default=date.today().isoformat())
    args = parser.parse_args()

    client = GitHubClient(require_auth=True)
    limits = client.check_auth()
    core = limits.get("resources", {}).get("core", {})
    print(
        f"Authenticated — API budget {core.get('remaining', '?')}/{core.get('limit', '?')} "
        f"(resets {core.get('reset', '?')})"
    )

    window_end = date.fromisoformat(args.end_date)

    manifest = read_json(MANIFEST_PATH)

    if args.search_only or (not args.enrich and not args.bootstrap_meta):
        manifest = run_search(client, window_end)

    if args.bootstrap_meta:
        if not manifest:
            manifest = read_json(MANIFEST_PATH)
        if manifest:
            bootstrap_meta(manifest)
            print(f"Bootstrapped meta for {len(manifest['pr_numbers'])} PRs")

    if args.enrich:
        run_enrich(client, limit=args.limit)


if __name__ == "__main__":
    main()
