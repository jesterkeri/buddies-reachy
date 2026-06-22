"""Per-agent 0G model configuration.

All inference runs on 0G (no bring-your-own-key — bundled inference is the
product's commerce model). Two supported modes:

Router mode (preferred for MVP / testing phase). One unified balance funds
every agent's inference; per-agent model selection still varies via
OG_MODEL_<AGENT>. Devs don't fund anything — Joshua funds the Router
balance and the chain debits per call.
    OG_ROUTER_KEY           Router API key (one for the whole app)
    OG_ROUTER_BASE_URL      Router endpoint (one for the whole app)
    OG_MODEL_<AGENT>        per-agent model id (or shared OG_MODEL)

Direct SDK mode (legacy / pre-Router). Each agent has its own provider
sub-account with a 1+ 0G collateral floor. Kept for backwards compat
while Joshua provisions the Router account.
    OG_KEY_<AGENT>          app-sk- token for that agent's sub-account
    OG_BASE_URL_<AGENT>     provider /v1 proxy URL from get-secret
    OG_MODEL_<AGENT>        canonical model string
Shared fallback: OG_KEY / OG_BASE_URL / OG_MODEL.

Router mode takes precedence when BOTH OG_ROUTER_KEY and OG_ROUTER_BASE_URL
are set, so flipping over is a config-only change with no code edits.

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
    """Resolve an agent's 0G model config.

    Router mode (OG_ROUTER_KEY + OG_ROUTER_BASE_URL set) takes precedence:
    all agents share the Router endpoint + key; only the model id varies.
    Otherwise fall back to per-agent Direct SDK env vars (OG_KEY_<AGENT>
    etc.) with shared OG_* as the legacy default.
    """
    s = _slug(agent_name)
    # #93 demo/ops remap: OG_ALIAS_<AGENT>=<OTHER_AGENT> resolves THIS agent's
    # creds from <OTHER>'s env vars — used to route an agent onto a WORKING
    # provider when its own is down (e.g. Chief/Radar's GLM-5 endpoint 404ing,
    # set OG_ALIAS_CHIEF=BUDDY / OG_ALIAS_RADAR=BUDDY to borrow the qwen creds).
    # The agent NAME is unchanged (UI + attribution stay "Chief"/"Radar"); only
    # the key/base_url/model lookup uses the alias slug. The value is an agent
    # name, not a secret.
    alias = _env(f"OG_ALIAS_{s}")
    rs = _slug(alias) if alias else s
    model = _env(f"OG_MODEL_{rs}", "OG_MODEL")

    # Router mode — preferred for MVP.
    router_key = _env("OG_ROUTER_KEY")
    router_url = _env("OG_ROUTER_BASE_URL")
    if router_key and router_url:
        if not model:
            raise RuntimeError(
                f"{agent_name}: Router mode is set (OG_ROUTER_KEY + "
                f"OG_ROUTER_BASE_URL) but OG_MODEL_{s} / shared OG_MODEL "
                f"is missing. Set one to pick the model for this agent."
            )
        return ModelConfig(agent=agent_name, api_key=router_key,
                           base_url=router_url, model=model)

    # Direct SDK mode (legacy).
    api_key = _env(f"OG_KEY_{rs}", "OG_KEY")
    base_url = _env(f"OG_BASE_URL_{rs}", "OG_BASE_URL")
    missing = [n for n, v in
               [("key", api_key), ("base_url", base_url), ("model", model)]
               if not v]
    if missing:
        raise RuntimeError(
            f"{agent_name}: missing 0G config ({', '.join(missing)}). "
            f"Set OG_ROUTER_KEY + OG_ROUTER_BASE_URL for Router mode, or "
            f"OG_*_{s} / shared OG_* for Direct SDK mode."
        )
    return ModelConfig(agent=agent_name, api_key=api_key, base_url=base_url,
                       model=model)


def all_model_configs() -> dict[str, ModelConfig]:
    return {name: load_model_config(name) for name in AGENT_NAMES}


# Triage keyword routing, lifted from buddies/staging src/shared/should-respond.ts
# DOMAIN_MAP. Used by the deterministic Step-2 of the triage ladder so most user
# turns route with ZERO extra LLM calls.
DOMAIN_KEYWORDS = {
    # triage.py builds word-boundary regexes from these with a trailing `s?`
    # so regular plurals work automatically ("audit" → "audits"). Irregular
    # plurals (y → ies, x → es) must be listed explicitly because regex
    # can't pluralize English. When adding entries, prefer the SINGULAR
    # form plus the explicit irregular plural where relevant.
    "Chief": ["task", "priority", "priorities", "standup", "meeting",
              "schedule", "deadline", "plan", "coordinate", "delegate",
              "assign", "focus", "today"],
    "Hawk": ["code", "review", "security", "bug", "vulnerability",
             "vulnerabilities", "test", "audit", "pr", "commit",
             "smart contract", "solidity", "reentrancy", "gas"],
    "Radar": ["research", "documentation", "docs", "dependency",
              "dependencies", "cve", "breaking change", "migration",
              "tutorial", "github", "advisory", "advisories"],
    "Bounty Hunter": ["hackathon", "bounty", "bounties", "grant",
                      "opportunity", "opportunities", "job", "freelance",
                      "competition", "prize", "gig"],
    "Buddy": ["food", "lunch", "dinner", "restaurant", "hotel", "break",
              "rest", "wellness", "coffee", "snack", "exercise", "stretch",
              "morale", "celebrate", "location", "cafe", "pizza",
              "recommend", "music", "playlist", "hydrate", "session"],
}

# Server ports
CORE_PORT = int(os.environ.get("BUDDIES_CORE_PORT", "3000"))
CONFIG_PORT = int(os.environ.get("BUDDIES_CONFIG_PORT", "3001"))
