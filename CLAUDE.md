# Buddies-on-Reachy — Claude Code Instructions

## What this is
The Eliza-free, Nosana-free rebuild of Buddies (5-agent productivity team) for the
0G Lagos Robotics hackathon. React frontend (copied from `buddies/staging`) + new
Python backend running all agents on **0G compute models only** (no bring-your-own-key
— bundled inference is the subscription model). Buddy is a voice-first receptionist
embodied by Reachy Mini (optional, detachable).

Agents: **Chief / Hawk / Radar / Bounty Hunter / Buddy**. Buddy is the only one that
speaks aloud + has a body; the other four run in the background and show in the webapp.

## Structure
```
frontend/   React 19 + Vite + Tailwind + Pixi.js (copied verbatim; 4 demo patches below)
backend/    Python FastAPI + asyncio
  api.py        core endpoints (:3000) + config-server compat (:3001)
  chat.py       async_chat_once against 0G Direct/Advanced
  config.py     per-agent 0G model resolution (env, GLM fallback) + triage keywords
  triage.py     intent triage ladder (@mention -> keyword -> default Buddy)
  agents/       registry + the 5 system prompts (prompts.py) + signature poses
reachy/     detachable voice/body adapter (3F) — lazy-imports reachy_mini
```

## Run
```bash
# backend (needs .env from 0G funding — see .env.example)
.venv/Scripts/python.exe backend/api.py        # serves :3000 + :3001
# frontend
cd frontend && npm install && npm run dev       # :5173, proxies /api -> :3000
```

## Frontend demo patches (reversible `frontend-demo-patches`)
1. `App.tsx` — onboarding bypass (boot straight to Dashboard)
2. `utils/agent-status.ts` + `settingsStore.ts` — `'0g'` is a FREE_PROVIDER + default, so all 5 agents show online without a key
3. `api/hooks.ts findTargetAgent` — always returns Buddy (receptionist); the `@<Agent>` hint rides through to backend triage
4. `sessionStore.ts` — session active on boot (so ChatRoom canSend is true)

## Models (all 0G — verify strings live via `0g-compute-cli inf list-providers`)
3-tier split (live 2026-06-11): **Hawk -> deepseek-v4-pro** (top coding model on the
network; reasoning arrives in a separate `reasoning_content` field, content is clean).
**Chief + Radar -> zai-org/GLM-5-FP8** via the shared `OG_*` vars (no per-agent lines).
**Buddy + Bounty Hunter -> qwen/qwen3-vl-30b-a3b-instruct** (fast instruct tier).
The Step-3 triage classifier runs on BUDDY's model for speed; Chief stays the router
in attribution. Reasoning models need max_tokens>=2000; chat.py retries once on empty
content (#103). gpt-oss-120b is GONE from the network (2026-06-11) — old plan obsolete.
Provider gotchas (full notes in Claude memory `reference_0g_provider_endpoint_gotchas`):
base_url = `<host>/v1/proxy`; the gateway 404s wrong paths AND bad keys identically;
new providers need one-time `inf acknowledge-provider`; `inf get-secret` needs
`--duration` to skip its interactive prompt.

**Two supported config modes** (config.py auto-selects):
- **Router mode (MVP / preferred):** `OG_ROUTER_KEY` + `OG_ROUTER_BASE_URL` once for
  the whole app; per-agent `OG_MODEL_<AGENT>` picks the model. One Joshua-funded
  balance, devs fund nothing.
- **Direct SDK mode (legacy):** per-agent `OG_{KEY,BASE_URL,MODEL}_<AGENT>`; missing
  falls back to shared `OG_*`. Each agent has its own provider sub-account with a
  1+ 0G collateral floor.

Router takes precedence when both pairs are set; partial Router setup
(only one of the two router vars) falls back to Direct.

## Endpoint contract
Core (:3000): `/api/agents`, `/api/agents/:id/worlds` (no-op), `/api/messaging/sessions`,
`.../sessions/:id/messages` (returns `{agentResponse:{text,responseId}}`),
`.../sessions/:id/messages` GET, `/api/buddies/states` ({data:[...]}), `/api/receipts`.
Config (:3001): `/autonomous-messages`, `/tasks` GET/POST, `/tasks/resume`, `/config`
GET/POST, `/config/test`, `/session` GET/POST, `/session-event`, `/onboarding` (mostly no-ops).

## Workflow rules (Joshua)
- Update `DONE.md` after every commit/deploy; keep `TASKS.md` active-only (both gitignored).
- 0G `get-secret` / `login` run in Joshua's own terminal, never via tools (key leak).
- Detailed task summaries; no fake/fallback data; dual-theme UI; no em-dashes in shipped copy.
- Plan of record: `%TEMP%/buddies_reachy_phase3.md` (v6, Codex-approved).

@DONE.md
@TASKS.md
