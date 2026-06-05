"""Ecosystem-aware canonical dependency identity.

Shared by:
- watch_subscriptions.profile_queries (query dedup + consent fingerprint)
- watch_loop._fingerprint (alert identity recomputed from ecosystem + name)
- watch_loop._merge_existing_collisions (collision grouping)
- watch_loop._phase_b_sync candidate-loop alias check
- watch_loop alert candidate normalization

Codex r5 CRITICAL — a partial fix at one site recreated the problem at
another. The contract is one shared identity function used everywhere
dep_name participates in a lookup key, dedup, fingerprint, or comparison.

Rules per ecosystem:
  - PyPI: PEP 503 — lowercase, collapse [-_.]+ to a single hyphen
    (zope.interface == zope-interface == zope_interface).
  - npm: lowercase (registry is case-insensitive).
  - Go: preserve case (module paths are case-sensitive; github.com/Owner/Repo
    is NOT the same module as github.com/owner/repo).
  - crates.io / anything else: preserve case (conservative default; v1.1
    may revisit once registry semantics are confirmed).

Identity tokens are ALWAYS lowercase for the ecosystem half so callers
can ignore casing variance there.
"""

from __future__ import annotations

import re

_PEP503_RE = re.compile(r"[-_.]+")


def normalize_dep_name(ecosystem: str, name: str) -> str:
    """Return the canonical-form dependency name for the given ecosystem.

    Pure function. Safe to call with empty / None inputs."""
    eco = (ecosystem or "").lower()
    raw = name or ""
    if eco == "pypi":
        return _PEP503_RE.sub("-", raw.lower())
    if eco == "npm":
        return raw.lower()
    return raw


def canonical_identity(ecosystem: str, name: str) -> str:
    """`<lower-ecosystem>:<normalized-dep-name>`. Stable hashable identity
    suitable for dedup keys, fingerprints, and equality comparisons across
    all the call sites listed in the module docstring."""
    return f"{(ecosystem or '').lower()}:{normalize_dep_name(ecosystem, name)}"
