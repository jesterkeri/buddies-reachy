"""Buddies-on-Reachy backend — FastAPI.

Two listeners (matches the copied frontend's expectations):
  :3000  core Eliza-compatible endpoints (§4.1) — window.location.origin/api/*
  :3001  config-server compatibility handlers (§4.2) — CONFIG_SERVER

The frontend sends every user message to Buddy's session (frontend patch 3);
the triage ladder routes to a specialist and (3B) Buddy relays. For 3A the chosen
agent's reply is returned directly and rendered as Buddy in the UI.
"""

import asyncio
import uuid
import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

import uvicorn

from config import CORE_PORT, CONFIG_PORT, load_model_config
from agents import AGENTS
from agents.prompts import SYSTEM_PROMPTS, AGENT_NAMES
from chat import timed_chat, ChatError
import triage

# ── In-memory state (resets on restart; demo-scoped) ──
SESSIONS: dict[str, dict] = {}          # sessionId -> {agentId, userId, messages: []}
AUTONOMOUS: list[dict] = []             # agent-to-agent / agent-to-user feed
RECEIPTS: list[dict] = []               # 0G call receipt trail (Codex-C)
AGENT_STATE: dict[str, dict] = {        # /api/buddies/states
    name: {"agentName": name, "status": "idle", "lastUpdated": int(time.time() * 1000)}
    for name in AGENT_NAMES
}

# agentId == name slug, stable across boots
def _agent_id(name: str) -> str:
    return name.lower().replace(" ", "-")

_ID_TO_NAME = {_agent_id(n): n for n in AGENT_NAMES}
_MODEL_CACHE: dict[str, object] = {}


def _model(name: str):
    if name not in _MODEL_CACHE:
        _MODEL_CACHE[name] = load_model_config(name)
    return _MODEL_CACHE[name]


def _now() -> int:
    return int(time.time() * 1000)


def _set_state(name: str, status: str, task: str | None = None):
    AGENT_STATE[name] = {"agentName": name, "status": status,
                         "currentTask": task, "lastUpdated": _now()}


def _record_receipt(agent: str, model: str, status: str, latency_ms: int, kind: str):
    RECEIPTS.append({"agent": agent, "provider": "0g", "model": model,
                     "status": status, "latencyMs": latency_ms, "kind": kind,
                     "timestamp": _now()})


# ════════════════════════════ CORE APP (:3000) ════════════════════════════
core_app = FastAPI(title="buddies-reachy core")
core_app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                        allow_headers=["*"])


@core_app.get("/api/agents")
async def list_agents():
    return {"agents": [{"id": _agent_id(n), "name": n} for n in AGENT_NAMES]}


@core_app.post("/api/agents/{agent_id}/worlds")
async def create_world(agent_id: str):
    return {}  # no-op: Eliza world artifact


@core_app.post("/api/messaging/sessions")
async def create_session(req: Request):
    body = await req.json()
    sid = f"sess-{uuid.uuid4().hex[:12]}"
    SESSIONS[sid] = {"agentId": body.get("agentId"), "userId": body.get("userId"),
                     "messages": []}
    return {"sessionId": sid}


@core_app.post("/api/messaging/sessions/{sid}/messages")
async def send_message(sid: str, req: Request):
    body = await req.json()
    content = (body.get("content") or "").strip()
    session = SESSIONS.get(sid)
    if session is None:
        # tolerate stale session (frontend retries by recreating)
        return {"error": "session not found"}, 404

    target = triage.route(content)
    _set_state(target, "working")
    try:
        cfg = _model(target)
        text, latency = await timed_chat(cfg, content, system=SYSTEM_PROMPTS[target])
        _record_receipt(target, cfg.model, "ok", latency, "chat")
        if target != "Buddy":
            # surface the specialist's raw work in the war-room feed
            AUTONOMOUS.append({"id": f"auto-{uuid.uuid4().hex[:10]}", "from": target,
                               "to": "User", "content": text, "timestamp": _now()})
    except (ChatError, RuntimeError) as e:
        # RuntimeError = missing 0G config (creds not yet funded/set in .env)
        _set_state(target, "idle")
        _record_receipt(target, getattr(_MODEL_CACHE.get(target), "model", "?"),
                        "error", 0, "chat")
        return {"agentResponse": {"text": f"({target} is unavailable: {e})",
                                  "responseId": f"err-{uuid.uuid4().hex[:8]}"}}

    _set_state(target, "idle")
    rid = f"resp-{uuid.uuid4().hex[:10]}"
    session["messages"].append({"id": rid, "from": target, "content": text,
                                "timestamp": _now()})
    return {"agentResponse": {"text": text, "responseId": rid}}


@core_app.get("/api/messaging/sessions/{sid}/messages")
async def get_messages(sid: str):
    session = SESSIONS.get(sid)
    return {"messages": session["messages"] if session else []}


@core_app.get("/api/buddies/states")
async def get_states():
    return {"data": list(AGENT_STATE.values())}


@core_app.get("/api/receipts")
async def get_receipts():
    return {"data": RECEIPTS[-50:]}


# ═══════════════════════════ CONFIG APP (:3001) ═══════════════════════════
config_app = FastAPI(title="buddies-reachy config-server")
config_app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                          allow_headers=["*"])


@config_app.get("/autonomous-messages")
async def autonomous_messages():
    return AUTONOMOUS[-100:]


@config_app.get("/tasks")
async def get_tasks():
    return {"data": []}  # agent-created board tasks (3B optional)


@config_app.post("/tasks")
async def post_tasks(req: Request):
    return {"ok": True}


@config_app.post("/tasks/resume")
async def resume_task(req: Request):
    return {"ok": True}


@config_app.get("/config")
async def get_config():
    # Report a usable all-0G default so the UI shows agents connected.
    return {"success": True, "data": {"defaultProvider": "0g", "perAgent": {}}}


@config_app.post("/config")
async def post_config(req: Request):
    return {"success": True}


@config_app.post("/config/test")
async def test_config(req: Request):
    return {"ok": True}


@config_app.get("/session")
async def get_session():
    return {}


@config_app.post("/session")
async def post_session(req: Request):
    return {"ok": True}


@config_app.post("/session-event")
async def session_event(req: Request):
    return {"ok": True}


@config_app.post("/onboarding")
async def onboarding(req: Request):
    return {"ok": True}


# ════════════════════════════════ RUN ════════════════════════════════════
async def run():
    core = uvicorn.Server(uvicorn.Config(core_app, host="0.0.0.0", port=CORE_PORT,
                                         log_level="info"))
    cfg = uvicorn.Server(uvicorn.Config(config_app, host="0.0.0.0", port=CONFIG_PORT,
                                        log_level="info"))
    await asyncio.gather(core.serve(), cfg.serve())


if __name__ == "__main__":
    asyncio.run(run())
