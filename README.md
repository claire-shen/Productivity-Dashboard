# PostHog Engineering Impact Dashboard

Identifies the most impactful engineers on [PostHog/posthog](https://github.com/PostHog/posthog) over the last 90 days using GitHub API data—not vanity metrics like LOC or raw commit count.

## Approach

**Composite score (70% contributor / 30% reviewer)** after min–max normalizing each metric across engineers with **≥3 merged PRs**. Bots (`[bot]`, `type: Bot`, denylist) are excluded from cohort and leaderboards.

### Contributor metrics
- **PR influence** — merged PRs with fewer revision cycles (`CHANGES_REQUESTED` rounds)
- **Cross-cutting** — distinct product areas touched (`frontend/`, `posthog/`, `rust/`, `products/`, etc.)
- **Consistency** — steady weekly merge cadence vs. one-off spikes
- **Issue resolution** — merged PRs with validated `closes`/`fixes #` linked to closed issues
- **Test coverage** — merged PRs that include test file paths

### Reviewer metrics
- **Reviews followed by author updates** — proxy: reviewer activity then author commits on the PR
- **Review responsiveness** — faster median time from PR open → first review
- **Review diversity** — distinct PR authors reviewed

## Setup

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env
```

The fetch scripts load `GITHUB_TOKEN` from `.env` automatically (also accepts `GH_TOKEN` / `GITHUB_PAT`). Without a PAT you are limited to 60 requests/hour and enrich will not finish in time.

## Data pipeline

```bash
# 1. Index merged PRs (date-sharded search, cached under data/)
python fetch.py --search-only

# 2. Enrich in background (resumable; safe to interrupt)
python fetch.py --enrich

# 3. Compute metrics → docs/metrics.json
python analyze.py
```

Re-run `analyze.py` as `data/pr/` fills in. Issue validation uses cached `data/issues/` from enrich.

## Dashboard

Open [docs/index.html](docs/index.html) locally or deploy `docs/` to **GitHub Pages** (Settings → Pages → `/docs` folder).

## Time

