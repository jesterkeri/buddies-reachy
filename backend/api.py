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
from fastapi.responses import JSONResponse

import uvicorn

from config import CORE_PORT, CONFIG_PORT, load_model_config
from agents import AGENTS
from agents.prompts import SYSTEM_PROMPTS, AGENT_NAMES, RELAY_TEMPLATE
from chat import timed_chat, ChatError
import triage
import triggers
import channel
import autonomous
import receipts
import director

# ── In-memory state (resets on restart; demo-scoped) ──
SESSIONS: dict[str, dict] = {}          # sessionId -> {agentId, userId, messages: []}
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
        # 404 with an "error" body so the frontend's isStaleSessionError() fires
        # and it recreates the session + retries (hooks.ts). A (dict, int) tuple
        # would NOT set the status in FastAPI — must use JSONResponse.
        return JSONResponse(status_code=404, content={"error": "session not found"})

    # Triage ladder picks the specialist; Buddy is always the voice the user hears.
    target = triage.route(content)
    # Track which call is in flight so an error receipt is attributed to the
    # right agent/kind (specialist chat vs Buddy relay) — Codex MINOR.
    call_agent, call_kind = target, "chat"
    try:
        cfg = _model(target)
        _set_state(target, "working")
        specialist_text, latency = await timed_chat(
            cfg, content, system=SYSTEM_PROMPTS[target])
        receipts.record(target, cfg.model, "ok", latency, "chat")
        _set_state(target, "idle")

        if target == "Buddy":
            reply = specialist_text
            channel.publish("Buddy", "User", reply)
        else:
            # specialist's raw work is war-room ONLY (to="Team"); if it were
            # to="User" the frontend would render it as a second chat bubble
            # alongside Buddy's relay (Codex MAJOR). Buddy's relay is the only
            # thing the user sees in the main chat.
            spec_msg = channel.publish(target, "Team", specialist_text)
            await triggers.evaluate(spec_msg, _model)  # e.g. Hawk CRITICAL -> Chief
            buddy_cfg = _model("Buddy")
            same_model = (buddy_cfg.base_url == cfg.base_url
                          and buddy_cfg.model == cfg.model)
            if same_model:
                # GLM-only branch: skip the extra paraphrase call to save latency;
                # Buddy voices the specialist's answer directly.
                reply = specialist_text
            else:
                call_agent, call_kind = "Buddy", "relay"
                _set_state("Buddy", "working")
                reply, r_latency = await timed_chat(
                    buddy_cfg,
                    RELAY_TEMPLATE.format(agent=target, content=specialist_text),
                    system=SYSTEM_PROMPTS["Buddy"], max_tokens=600)
                receipts.record("Buddy", buddy_cfg.model, "ok", r_latency, "relay")
                _set_state("Buddy", "idle")
    except (ChatError, RuntimeError) as e:
        # RuntimeError = missing 0G config (creds not yet funded/set in .env)
        _set_state(target, "idle")
        _set_state("Buddy", "idle")  # relay may have left Buddy 'working' (Codex MINOR)
        receipts.record(call_agent, getattr(_MODEL_CACHE.get(call_agent), "model", "?"),
                        "error", 0, call_kind)
        return {"agentResponse": {"text": f"({call_agent} is unavailable: {e})",
                                  "responseId": f"err-{uuid.uuid4().hex[:8]}"}}

    rid = f"resp-{uuid.uuid4().hex[:10]}"
    session["messages"].append({"id": rid, "from": "Buddy", "content": reply,
                                "timestamp": _now()})
    # routedTo lets the voice adapter play the specialist's signature pose
    # (relay-quote) before Buddy speaks. Harmless extra field for the web UI.
    return {"agentResponse": {"text": reply, "responseId": rid, "routedTo": target}}


@core_app.get("/api/messaging/sessions/{sid}/messages")
async def get_messages(sid: str):
    session = SESSIONS.get(sid)
    return {"messages": session["messages"] if session else []}


@core_app.get("/api/buddies/states")
async def get_states():
    return {"data": list(AGENT_STATE.values())}


@core_app.get("/api/receipts")
async def get_receipts():
    return {"data": receipts.recent(50)}


@core_app.post("/api/director/run")
async def director_run():
    # Kicks off the scripted demo scene; returns immediately, plays out async.
    if director.is_running():
        return {"started": False, "reason": "already running"}
    asyncio.create_task(director.run_demo(_model))
    return {"started": True}


@core_app.get("/api/director/status")
async def director_status():
    return {"running": director.is_running()}


# ═══════════════════════════ CONFIG APP (:3001) ═══════════════════════════
config_app = FastAPI(title="buddies-reachy config-server")
config_app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                          allow_headers=["*"])


@config_app.get("/autonomous-messages")
async def autonomous_messages():
    return channel.recent(100)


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
    return {"success": True}  # SettingsPage checks data.success (Codex MINOR)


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
_STOP = asyncio.Event()


@core_app.on_event("startup")
async def _start_autonomous():
    tasks = await autonomous.start(_STOP, _model)
    if tasks:
        print(f"[buddies] autonomous loops running ({len(tasks)} tasks)")


async def run():
    core = uvicorn.Server(uvicorn.Config(core_app, host="0.0.0.0", port=CORE_PORT,
                                         log_level="info"))
    cfg = uvicorn.Server(uvicorn.Config(config_app, host="0.0.0.0", port=CONFIG_PORT,
                                        log_level="info"))
    await asyncio.gather(core.serve(), cfg.serve())


if __name__ == "__main__":
    asyncio.run(run())
