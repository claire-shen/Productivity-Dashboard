"""Metric computation helpers."""

from __future__ import annotations

import re
import statistics
from collections import defaultdict
from datetime import datetime
from typing import Any

from lib.bots import is_bot

PRODUCT_PREFIXES = {
    "frontend",
    "posthog",
    "ee",
    "rust",
    "products",
    "nodejs",
    "livestream",
    "common",
    "cli",
    "services",
    "terraform",
}
IGNORE_PREFIXES = {".github", "docs", ".agents", "bin", "scripts", "docker", "patches"}

CLOSE_RE = re.compile(r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)", re.I)
TEST_RE = re.compile(
    r"(^|/)(test_|_test\.|\.test\.|\.spec\.|__tests__|/tests/|playwright/)",
    re.I,
)

METRIC_IDS = [
    "pr_influence",
    "cross_cutting",
    "consistency",
    "issue_resolution",
    "test_coverage",
    "reviewer_value",
    "review_responsiveness",
    "review_diversity",
]

METRIC_LABELS = {
    "pr_influence": "PR influence (low revision cycles)",
    "cross_cutting": "Cross-cutting impact (product areas)",
    "consistency": "Consistency (steady weekly shipping)",
    "issue_resolution": "Issue resolution (closes/fixes #)",
    "test_coverage": "Test coverage (PRs with test files)",
    "reviewer_value": "Reviews followed by author updates",
    "review_responsiveness": "Review responsiveness (faster first review)",
    "review_diversity": "Review diversity (distinct authors)",
}


def parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def top_level_area(filename: str) -> str | None:
    """Return a whitelisted product directory for a changed file, or None.

    Root-level paths (package.json, pnpm-lock.yaml, etc.) are not product areas.
    Only paths under known monorepo product dirs count toward cross-cutting.
    """
    if not filename or "/" not in filename:
        return None
    top = filename.split("/", 1)[0]
    if top in IGNORE_PREFIXES or top.startswith("."):
        return None
    if top in PRODUCT_PREFIXES:
        return top
    return None


def format_product_areas(areas: set[str] | list[str], limit: int = 6) -> str:
    """Human-readable product dirs for bullets (names only, no filenames)."""
    ordered = sorted(a for a in areas if a in PRODUCT_PREFIXES)[:limit]
    if not ordered:
        return ""
    return ", ".join(ordered)


def is_test_file(filename: str) -> bool:
    return bool(TEST_RE.search(filename))


def revision_cycles(reviews: list[dict]) -> int:
    """ Count the number of revision cycles in a given list of reviews. """
    
    cycles = 0
    for r in reviews:
        if is_bot((r.get("user") or {}).get("login"), (r.get("user") or {}).get("type")):
            continue
        if r.get("state") == "CHANGES_REQUESTED":
            cycles += 1
    return cycles


def extract_issue_refs(body: str) -> list[int]:
    """ Extract issue references from a given body. """
    return [int(m) for m in CLOSE_RE.findall(body or "")]


def consistency_score(merge_dates: list[datetime]) -> float:
    """ Calculate the consistency score for a given list of merge dates. """
    
    if not merge_dates:
        return 0.0
    weeks: dict[str, int] = defaultdict(int)
    for d in merge_dates:
        key = d.strftime("%G-W%V")
        weeks[key] += 1
    active_weeks = len(weeks)
    counts = list(weeks.values())
    if len(counts) < 2:
        cv_penalty = 0.0
    else:
        mean = statistics.mean(counts)
        cv = statistics.stdev(counts) / mean if mean else 0
        cv_penalty = min(cv, 2.0) / 2.0
    return (active_weeks / 13.0) * (1.0 - 0.5 * cv_penalty)


def min_max_normalize(values: dict[str, float], invert: bool = False) -> dict[str, float]:
    """ Normalize a given dictionary of values using min-max scaling. """
    if not values:
        return {}
    vals = list(values.values())
    lo, hi = min(vals), max(vals)
    out = {}
    for k, v in values.items():
        if hi == 0:
            out[k] = 0.0
        elif hi == lo:
            out[k] = 0.5
        else:
            norm = (v - lo) / (hi - lo)
            out[k] = 1.0 - norm if invert else norm
    return out


def median_hours_review_responses(
    review_events: list[tuple[float, float]],
) -> float | None:
    """ Calculate the median hours to first review for a given list of review events.
    Each event is (hours_to_first_review, hours_to_last_review) - precomputed. """
    
    if not review_events:
        return None
    return statistics.median(review_events)
