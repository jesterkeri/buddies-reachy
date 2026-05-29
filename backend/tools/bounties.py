"""Real Bounty Hunter source: Devpost's public hackathons API.

This is a REAL tool, not a stub — it fetches live hackathon listings from
devpost.com/api/hackathons (no key required). When the Bounty Hunter agent is
asked about live opportunities, the backend calls fetch_devpost(), strips the
prize HTML, and injects the listings into the user prompt as ground-truth
context. The agent then ranks/filters them with a real 0G call. This replaces
the fabrication path (per the Codex audit) for at least one specialist.

If the fetch fails (network, rate-limit, format change) we return [] and let the
agent's TOOL_HONESTY suffix in its prompt handle it gracefully ("live feeds are
on the roadmap; here's what I'd look at given your stack…").
"""

import json
import re
import urllib.request

_URL = "https://devpost.com/api/hackathons"
_HTML_TAG = re.compile(r"<[^>]+>")


def _strip_html(s: str | None) -> str:
    if not s:
        return ""
    return _HTML_TAG.sub("", s).strip()


def fetch_devpost(limit: int = 8, timeout: float = 8.0) -> list[dict]:
    """Return up to `limit` open hackathons from Devpost, each with title, url,
    prize, deadline, themes, open_state. Empty list on failure (caller decides
    how to degrade)."""
    try:
        req = urllib.request.Request(
            f"{_URL}?per_page={limit}",
            headers={"User-Agent": "buddies-reachy/0.1"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
    except Exception:
        return []

    out = []
    for h in (data.get("hackathons") or [])[:limit]:
        out.append({
            "title": (h.get("title") or "").strip(),
            "url": h.get("url") or "",
            "prize": _strip_html(h.get("prize_amount")),
            "deadline": (h.get("submission_period_dates") or "").strip(),
            "themes": [t.get("name", "") for t in (h.get("themes") or [])],
            "open_state": h.get("open_state") or "",
        })
    return out


def format_listings(items: list[dict]) -> str:
    """A compact, markdown-friendly block to splice into an agent prompt."""
    if not items:
        return ""
    lines = [
        "## Live hackathon listings (fetched just now from devpost.com — REAL data, NOT examples)",
        "",
    ]
    for i, it in enumerate(items, 1):
        themes = (", ".join(t for t in it["themes"] if t)) or "—"
        prize = it["prize"] or "prize TBD"
        lines.append(
            f"{i}. [{it['title']}]({it['url']}) — **{prize}** — {it['deadline']} — themes: {themes}"
        )
    return "\n".join(lines)
