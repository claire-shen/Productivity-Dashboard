#!/usr/bin/env python3
"""Compute impact metrics from cached PR data."""

from __future__ import annotations

import re
import statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from lib.bots import is_bot
from lib.cache import DATA_DIR, MANIFEST_PATH, ISSUES_DIR, PR_DIR, read_json, write_json
from lib.github_client import OWNER, REPO, GitHubClient  # loads .env via github_client
from lib.metrics import (
    METRIC_IDS,
    METRIC_LABELS,
    PRODUCT_PREFIXES,
    consistency_score,
    extract_issue_refs,
    format_product_areas,
    is_test_file,
    min_max_normalize,
    parse_dt,
    revision_cycles,
    top_level_area,
)

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "docs" / "metrics.json"
MIN_MERGES = 3
CONTRIBUTOR_WEIGHT = 0.7
REVIEWER_WEIGHT = 0.3

CONTRIBUTOR_METRICS = [
    "pr_influence",
    "cross_cutting",
    "consistency",
    "issue_resolution",
    "test_coverage",
]
REVIEWER_METRICS = [
    "reviewer_value",
    "review_responsiveness",
    "review_diversity",
]


def load_pr_bundle(number: int) -> dict[str, Any]:
    """ Load a PR bundle from a given number. """
    
    d = PR_DIR / str(number)
    return {
        "meta": read_json(d / "meta.json"),
        "files": read_json(d / "files.json"),
        "reviews": read_json(d / "reviews.json"),
        "commits": read_json(d / "commits.json"),
    }


def pr_fully_cached(number: int) -> bool:
    """ Check if a PR bundle is fully cached. """
    
    d = PR_DIR / str(number)
    return (
        (d / "meta.json").exists()
        and (d / "files.json").exists()
        and (d / "reviews.json").exists()
        and (d / "commits.json").exists()
    )


def validate_issue(client: GitHubClient | None, num: int) -> bool:
    """ Validate an issue by checking if it is closed and not associated with a PR. """
    
    path = ISSUES_DIR / f"{num}.json"
    cached = read_json(path)
    if cached is not None:
        return (
            cached.get("state") == "closed"
            and cached.get("pull_request") is None
        )
    if not client:
        return False
    try:
        issue = client.get(f"/repos/{OWNER}/{REPO}/issues/{num}")
        write_json(path, issue)
        return issue.get("state") == "closed" and issue.get("pull_request") is None
    except Exception:
        return False


def reviewer_followed_by_commits(
    reviews: list[dict], commits: list[dict], reviewer: str, author: str
) -> bool:
    """ Check if a reviewer followed by commits. """
    
    if is_bot(reviewer) or reviewer == author:
        return False
    rev_times = []
    for r in reviews:
        u = (r.get("user") or {}).get("login")
        if u != reviewer or is_bot(u, (r.get("user") or {}).get("type")):
            continue
        t = parse_dt(r.get("submitted_at"))
        if t:
            rev_times.append(t)
    if not rev_times:
        return False
    first_rev = min(rev_times)
    for c in commits:
        commit = c.get("commit") or {}
        t = parse_dt((commit.get("committer") or {}).get("date"))
        if not t:
            t = parse_dt((commit.get("author") or {}).get("date"))
        if t and t > first_rev:
            return True
    return False


def build_bullets(login: str, raw: dict, norm: dict, extras: dict) -> list[str]:
    """ Build a list of bullets for a given login. """
    
    bullets = []
    merges = extras.get("merge_count", 0)
    areas = [a for a in extras.get("areas", []) if a in PRODUCT_PREFIXES]
    if merges:
        area_names = format_product_areas(areas)
        area_txt = (
            f" across {len(areas)} product areas ({area_names})" if area_names else ""
        )
        bullets.append(f"{merges} merged PRs{area_txt} in the last 90 days")

    enriched = extras.get("enriched_prs", 0)
    test_pct = extras.get("test_pct")
    issue_cnt = extras.get("issue_count", 0)
    if enriched > 0 and test_pct is not None:
        bullets.append(
            f"{extras.get('test_prs', 0)}/{enriched} enriched PRs included test files"
            + (f"; {issue_cnt} closed linked issues" if issue_cnt else "")
        )
    elif issue_cnt:
        bullets.append(f"{issue_cnt} merged PRs closed linked issues")

    rev_count = extras.get("reviews_given", 0)
    med_h = extras.get("median_review_hours")
    authors = extras.get("distinct_authors_reviewed", 0)
    if rev_count:
        med_txt = f"median first-review {med_h:.1f}h" if med_h is not None else "timely reviews"
        bullets.append(
            f"{rev_count} PRs reviewed ({med_txt}); {authors} distinct authors"
        )

    # Highlight strongest normalized metrics
    ranked = sorted(
        [(k, norm.get(k, 0)) for k in METRIC_IDS if k in norm],
        key=lambda x: -x[1],
    )[:2]
    for mid, score in ranked:
        if score >= 0.75 and len(bullets) < 3:
            bullets.append(f"Strong on {METRIC_LABELS[mid]} (top tier)")

    return bullets[:3]


def run_analyze(fetch_issues: bool = False) -> dict:
    """ Run the analysis. """
    
    manifest = read_json(MANIFEST_PATH)
    if not manifest:
        raise SystemExit("Missing data/manifest.json — run fetch.py --search-only first")

    client = GitHubClient() if fetch_issues else None
    pr_numbers = manifest["pr_numbers"]
    prs_meta = manifest.get("prs", {})
    window_start = parse_dt(manifest.get("window_start") + "T00:00:00+00:00")
    window_end = parse_dt(manifest.get("window_end") + "T23:59:59+00:00")

    # Aggregates per human login
    merge_dates: dict[str, list[datetime]] = defaultdict(list)
    merge_count: dict[str, int] = defaultdict(int)
    enriched_prs_by_author: dict[str, int] = defaultdict(int)
    revision_by_author: dict[str, list[int]] = defaultdict(list)
    areas_by_author: dict[str, set[str]] = defaultdict(set)
    test_prs: dict[str, int] = defaultdict(int)
    issue_prs: dict[str, int] = defaultdict(int)

    review_hours: dict[str, list[float]] = defaultdict(list)
    reviews_followed: dict[str, int] = defaultdict(int)
    authors_reviewed: dict[str, set[str]] = defaultdict(set)
    reviews_given: dict[str, int] = defaultdict(int)

    cached_full = 0
    issue_cache: dict[int, bool] = {}

    for num in pr_numbers:
        meta = read_json(PR_DIR / str(num) / "meta.json")
        if not meta:
            m = prs_meta.get(str(num)) or prs_meta.get(num)
            if m:
                meta = m if "author_login" in m else {
                    "number": num,
                    "body": m.get("body", ""),
                    "created_at": m.get("created_at"),
                    "merged_at": m.get("merged_at") or m.get("closed_at"),
                    "author_login": m.get("author_login"),
                    "author_type": m.get("author_type"),
                    "html_url": m.get("html_url"),
                }

        if not meta:
            continue

        merged_at = parse_dt(meta.get("merged_at"))
        if merged_at and window_start and window_end:
            if merged_at < window_start or merged_at > window_end:
                continue

        author = meta.get("author_login")
        if is_bot(author, meta.get("author_type")):
            continue

        if merged_at:
            merge_dates[author].append(merged_at)
        merge_count[author] += 1

        bundle = load_pr_bundle(num)
        if pr_fully_cached(num):
            cached_full += 1
            enriched_prs_by_author[author] += 1

        files = bundle.get("files") or []
        reviews = bundle.get("reviews") or []
        commits = bundle.get("commits") or []

        if reviews is not None:
            revision_by_author[author].append(revision_cycles(reviews))

        if files:
            for f in files:
                area = top_level_area(f.get("filename", ""))
                if area:
                    areas_by_author[author].add(area)
            if any(is_test_file(f.get("filename", "")) for f in files):
                test_prs[author] += 1

        body = meta.get("body") or ""
        refs = extract_issue_refs(body)
        if refs and files is not None:
            ok = False
            for ref in refs:
                if ref not in issue_cache:
                    issue_cache[ref] = validate_issue(client, ref)
                if issue_cache[ref]:
                    ok = True
            if ok:
                issue_prs[author] += 1

        created = parse_dt(meta.get("created_at"))
        seen_reviewers: set[str] = set()
        for r in reviews or []:
            reviewer = (r.get("user") or {}).get("login")
            if is_bot(reviewer, (r.get("user") or {}).get("type")):
                continue
            if reviewer == author:
                continue
            if reviewer not in seen_reviewers:
                seen_reviewers.add(reviewer)
                reviews_given[reviewer] += 1
                authors_reviewed[reviewer].add(author)
            submitted = parse_dt(r.get("submitted_at"))
            if created and submitted and submitted >= created:
                hours = (submitted - created).total_seconds() / 3600
                review_hours[reviewer].append(hours)

        for reviewer in seen_reviewers:
            if commits and reviewer_followed_by_commits(reviews, commits, reviewer, author):
                reviews_followed[reviewer] += 1

    # Eligible cohort
    eligible = [l for l, c in merge_count.items() if c >= MIN_MERGES and not is_bot(l)]

    raw_scores: dict[str, dict[str, float]] = {l: {} for l in eligible}

    for login in eligible:
        cycles = revision_by_author.get(login, [0])
        avg_cycles = statistics.mean(cycles) if cycles else 0
        raw_scores[login]["pr_influence"] = 1.0 / (1.0 + avg_cycles)

        raw_scores[login]["cross_cutting"] = float(len(areas_by_author.get(login, set())))

        raw_scores[login]["consistency"] = consistency_score(merge_dates.get(login, []))

        m = merge_count[login]
        raw_scores[login]["issue_resolution"] = issue_prs.get(login, 0) / m if m else 0
        raw_scores[login]["test_coverage"] = test_prs.get(login, 0) / m if m else 0

        rh = review_hours.get(login, [])
        if rh:
            raw_scores[login]["review_responsiveness"] = 1.0 / (1.0 + statistics.median(rh))
        else:
            raw_scores[login]["review_responsiveness"] = 0.0

        raw_scores[login]["reviewer_value"] = float(reviews_followed.get(login, 0))
        raw_scores[login]["review_diversity"] = float(len(authors_reviewed.get(login, set())))

    # Normalize per metric
    normalized: dict[str, dict[str, float]] = {l: {} for l in eligible}
    for mid in METRIC_IDS:
        vals = {l: raw_scores[l].get(mid, 0) for l in eligible}
        invert = mid == "review_responsiveness"  # already inverted in raw
        norm = min_max_normalize(vals, invert=False)
        for l, v in norm.items():
            normalized[l][mid] = v

    subs = {}
    composite = {}
    for login in eligible:
        c_vals = [normalized[login].get(m, 0) for m in CONTRIBUTOR_METRICS]
        c_sub = sum(c_vals) / len(c_vals) if c_vals else 0
        if reviews_given.get(login, 0) > 0:
            r_vals = [normalized[login].get(m, 0) for m in REVIEWER_METRICS]
            r_sub = sum(r_vals) / len(r_vals) if r_vals else 0
        else:
            r_sub = 0.0
        subs[login] = {"contributor": c_sub, "reviewer": r_sub}
        composite[login] = CONTRIBUTOR_WEIGHT * c_sub + REVIEWER_WEIGHT * r_sub

    ranked = sorted(eligible, key=lambda l: -composite[l])
    top5 = []
    for i, login in enumerate(ranked[:5]):
        m = merge_count[login]
        extras = {
            "merge_count": m,
            "enriched_prs": enriched_prs_by_author.get(login, 0),
            "areas": sorted(
                a for a in areas_by_author.get(login, set()) if a in PRODUCT_PREFIXES
            ),
            "test_pct": test_prs.get(login, 0) / m if m else 0,
            "test_prs": test_prs.get(login, 0),
            "issue_count": issue_prs.get(login, 0),
            "reviews_given": reviews_given.get(login, 0),
            "median_review_hours": (
                statistics.median(review_hours[login]) if review_hours.get(login) else None
            ),
            "distinct_authors_reviewed": len(authors_reviewed.get(login, [])),
        }
        top5.append(
            {
                "rank": i + 1,
                "login": login,
                "profile_url": f"https://github.com/{login}",
                "composite": round(composite[login], 4),
                "composite_pct": round(composite[login] * 100, 1),
                "contributor_sub": round(subs[login]["contributor"], 4),
                "reviewer_sub": round(subs[login]["reviewer"], 4),
                "bullets": build_bullets(login, raw_scores[login], normalized[login], extras),
            }
        )

    leaderboards = {}
    for mid in METRIC_IDS:
        vals = [(l, raw_scores[l].get(mid, 0), normalized[l].get(mid, 0)) for l in eligible]
        vals.sort(key=lambda x: -x[2])
        leaderboards[mid] = [
            {
                "rank": i + 1,
                "login": l,
                "profile_url": f"https://github.com/{l}",
                "raw": round(r, 4),
                "normalized": round(n, 4),
                "normalized_pct": round(n * 100, 1),
                "in_top5_composite": l in ranked[:5],
            }
            for i, (l, r, n) in enumerate(vals[:100])
        ]

    engineers = {}
    for login in eligible:
        engineers[login] = {
            "raw": {k: round(raw_scores[login].get(k, 0), 4) for k in METRIC_IDS},
            "normalized": {k: round(normalized[login].get(k, 0), 4) for k in METRIC_IDS},
            "composite": round(composite[login], 4),
            "merge_count": merge_count[login],
        }

    result = {
        "meta": {
            "repo": manifest.get("repo", f"{OWNER}/{REPO}"),
            "window_days": manifest.get("window_days", 90),
            "window_start": manifest.get("window_start"),
            "window_end": manifest.get("window_end"),
            "generated_at": datetime.utcnow().isoformat() + "Z",
            "prs_total": len(pr_numbers),
            "prs_cached": cached_full,
            "eligible_engineers": len(eligible),
            "min_merges_filter": MIN_MERGES,
        },
        "methodology": {
            "composite_weights": {"contributor": CONTRIBUTOR_WEIGHT, "reviewer": REVIEWER_WEIGHT},
            "normalization": "min-max per metric across eligible cohort (3+ merges, non-bot)",
            "bot_exclusion": "GitHub Bot type, [bot] suffix, and known bot accounts",
            "metrics": {mid: METRIC_LABELS[mid] for mid in METRIC_IDS},
        },
        "top5": top5,
        "leaderboards": leaderboards,
        "engineers": engineers,
    }

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    write_json(OUTPUT, result)
    # Also copy to root for local dev
    write_json(ROOT / "metrics.json", result)
    print(f"Wrote {OUTPUT} — {len(eligible)} engineers, top: {ranked[0] if ranked else 'n/a'}")
    print(f"Coverage: {cached_full}/{len(pr_numbers)} PRs fully cached")
    return result


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("--fetch-issues", action="store_true", help="Validate issues via API (slow)")
    args = p.parse_args()
    run_analyze(fetch_issues=args.fetch_issues)
