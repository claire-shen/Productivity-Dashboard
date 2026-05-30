"""Bot detection for contributors and reviewers."""

BOT_DENYLIST = frozenset(
    {
        "dependabot[bot]",
        "github-actions[bot]",
        "renovate[bot]",
        "posthog-bot",
        "codecov[bot]",
        "greptile-apps[bot]",
        "cursor[bot]",
        "devin-ai-integration[bot]",
        "posthog-cloud[bot]",
        "posthog-app[bot]",
    }
)


def is_bot(login: str | None, user_type: str | None = None) -> bool:
    if not login:
        return True
    if user_type == "Bot":
        return True
    if login.endswith("[bot]"):
        return True
    return login.lower() in {b.lower() for b in BOT_DENYLIST}
