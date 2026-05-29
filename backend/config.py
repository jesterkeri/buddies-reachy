"""Per-agent 0G model configuration.

All inference runs on 0G Direct/Advanced (no bring-your-own-key — bundled
inference is the product's subscription model). Each agent maps to a 0G provider
sub-account via three env vars; if an agent's specific vars are unset it falls
back to the shared default (the already-funded GLM-5-FP8 sub-account). This makes
the funding-preflight collapse branches (§7) work with zero code change:
  - 3-model branch: set Radar/Bounty -> gpt-oss, Chief/Buddy -> Qwen3 env vars.
  - GLM-only branch: set nothing; every agent falls back to the GLM default.

Env per agent (AGENT is the upper-snake name, e.g. BOUNTY_HUNTER):
    OG_KEY_<AGENT>        app-sk- token for that agent's provider sub-account
    OG_BASE_URL_<AGENT>   provider /v1 proxy URL from get-secret
    OG_MODEL_<AGENT>      canonical model string
Shared fallback: OG_KEY / OG_BASE_URL / OG_MODEL (the GLM-5 default).

Addresses/tokens are trimmed (Vercel-style paste-newline guard).
"""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

from agents.prompts import AGENT_NAMES

# Load the repo-root .env (parent of backend/) before resolving any model config.
# Without this, a filled .env is ignored and every live call returns "missing 0G
# config". Also falls back to a .env in backend/ or cwd if present.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(_REPO_ROOT, ".env"))
load_dotenv()  # also pick up backend/.env or cwd .env if that's where it lives


def _env(*names: str) -> str | None:
    for n in names:
        v = os.environ.get(n)
        if v and v.strip():
            return v.strip()
    return None


def _slug(agent_name: str) -> str:
    return agent_name.upper().replace(" ", "_")


@dataclass(frozen=True)
class ModelConfig:
    agent: str
    api_key: str
    base_url: str
    model: str


def load_model_config(agent_name: str) -> ModelConfig:
    """Resolve an agent's 0G model config: agent-specific env, else shared default."""
    s = _slug(agent_name)
    api_key = _env(f"OG_KEY_{s}", "OG_KEY")
    base_url = _env(f"OG_BASE_URL_{s}", "OG_BASE_URL")
    model = _env(f"OG_MODEL_{s}", "OG_MODEL")
    missing = [n for n, v in [("key", api_key), ("base_url", base_url), ("model", model)] if not v]
    if missing:
        raise RuntimeError(
            f"{agent_name}: missing 0G config ({', '.join(missing)}). "
            f"Set OG_*_{s} or the shared OG_* fallback in .env."
        )
    return ModelConfig(agent=agent_name, api_key=api_key, base_url=base_url, model=model)


def all_model_configs() -> dict[str, ModelConfig]:
    return {name: load_model_config(name) for name in AGENT_NAMES}


# Triage keyword routing, lifted from buddies/staging src/shared/should-respond.ts
# DOMAIN_MAP. Used by the deterministic Step-2 of the triage ladder so most user
# turns route with ZERO extra LLM calls.
DOMAIN_KEYWORDS = {
    "Chief": ["task", "priority", "standup", "meeting", "schedule", "deadline",
              "plan", "coordinate", "delegate", "assign", "focus", "today"],
    "Hawk": ["code", "review", "security", "bug", "vulnerability", "test", "audit",
             "pr", "commit", "smart contract", "solidity", "reentrancy", "gas"],
    "Radar": ["research", "documentation", "docs", "dependency", "cve",
              "breaking change", "migration", "tutorial", "github", "advisory"],
    "Bounty Hunter": ["hackathon", "bounty", "grant", "opportunity", "job",
                      "freelance", "competition", "prize", "gig"],
    "Buddy": ["food", "lunch", "dinner", "restaurant", "hotel", "break", "rest",
              "wellness", "coffee", "snack", "exercise", "stretch", "morale",
              "celebrate", "location", "cafe", "pizza", "recommend", "music",
              "playlist", "hydrate", "session"],
}

# Server ports
CORE_PORT = int(os.environ.get("BUDDIES_CORE_PORT", "3000"))
CONFIG_PORT = int(os.environ.get("BUDDIES_CONFIG_PORT", "3001"))
