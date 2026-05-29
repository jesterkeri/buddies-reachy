"""Buddies-on-Reachy backend — FastAPI.

Two listeners (matches the copied frontend's expectations):
  :3000  core Eliza-compatible endpoints (§4.1) — window.location.origin/api/*
  :3001  config-server compatibility handlers (§4.2) — CONFIG_SERVER

The frontend sends every user message to Buddy's session (frontend patch 3);
the triage ladder routes to a specialist and (3B) Buddy relays. For 3A the chosen
agent's reply is returned directly and rendered as Buddy in the UI.
"""

import asyncio
import re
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
import pending_log
import memory
import storage_client
from tools import bounties

# Narrow phrases so "the job failed" / "grant access" don't trigger Devpost.
_BOUNTY_INTENT = re.compile(
    r"\b("
    r"bount(?:y|ies)|hackathon(?:s)?|opportunit(?:y|ies)|"
    r"grant\s+program(?:s)?|freelance(?:\s+gig)?(?:s)?|"
    r"job\s+opening(?:s)?"
    r")\b",
    re.IGNORECASE,
)

# ── In-memory state (resets on restart; demo-scoped) ──
SESSIONS: dict[str, dict] = {}          # sessionId -> {agentId, userId, messages: []}

# Persistence Phase 1 §2: active frontend chat-sessions keyed by session_id from
# the lifecycle event. Holds the per-session msg/channel buffers that will feed
# the END summarizer (P1.6). Cleared on END once the memory write enqueues.
ACTIVE_SESSIONS: dict[str, dict] = {}   # session_id -> {user_id, started_at, ended_at, channel_msgs, chat_msgs}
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

    # P1.3 write-ahead: record the user's turn before any LLM work.
    pending_log.append_current("chat_user", {"content": content, "session_id": sid})

    # Triage: explicit @mention/name -> that agent answers AS itself; inferred or
    # untagged -> Buddy receptionist relays. The frontend's findTargetAgent uses
    # the same rule, so the displayed author matches who actually answers.
    target, explicit = triage.route(content)
    call_agent, call_kind = target, "chat"
    try:
        cfg = _model(target)
        _set_state(target, "working")

        # Real tool: if Bounty Hunter is asked about live opportunities, fetch
        # actual hackathons from Devpost and inject them as ground truth before
        # the LLM ranks them. Replaces the fabrication path for at least one
        # specialist (Codex audit's #1 hallucination risk).
        augmented = content
        if target == "Bounty Hunter" and _BOUNTY_INTENT.search(content):
            loop = asyncio.get_running_loop()
            items = await loop.run_in_executor(None, bounties.fetch_devpost)
            if items:
                channel.publish("Bounty Hunter", "Team",
                                f"Pulled {len(items)} live hackathons from "
                                f"devpost.com — ranking now.")
                augmented = (
                    f"{content}\n\n{bounties.format_listings(items)}\n\n"
                    "Rank these for me. Lead with the top match, include the prize "
                    "amount, deadline, and the live URL exactly as given."
                )

        specialist_text, latency = await timed_chat(
            cfg, augmented, system=SYSTEM_PROMPTS[target])
        receipts.record(target, cfg.model, "ok", latency, "chat")
        _set_state(target, "idle")

        # Fire cross-agent triggers on the specialist's output (e.g. Hawk CRITICAL
        # -> Chief), regardless of how the agent was invoked. War-room provenance.
        await triggers.evaluate(
            {"id": f"t-{uuid.uuid4().hex[:8]}", "from": target, "to": "Team",
             "content": specialist_text}, _model)

        if target == "Buddy":
            reply = specialist_text
            channel.publish("Buddy", "User", reply)
        elif explicit:
            # User explicitly asked for this agent — it answers AS itself; the
            # frontend renders the bubble under that agent's name. Also drop a
            # war-room copy for provenance (to="Team" -> not duplicated in chat).
            reply = specialist_text
            channel.publish(target, "Team", specialist_text)
        else:
            # Inferred routing — specialist's raw work goes war-room only and
            # Buddy relays to the chat (the only main-chat bubble).
            channel.publish(target, "Team", specialist_text)
            buddy_cfg = _model("Buddy")
            same_model = (buddy_cfg.base_url == cfg.base_url
                          and buddy_cfg.model == cfg.model)
            if same_model:
                # GLM-only: skip the extra paraphrase call; Buddy voices it.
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
    # P1.3 write-ahead: record the chat reply (as seen by the user, attributed
    # to Buddy in the receptionist case; routedTo carries the true author).
    pending_log.append_current("chat_reply", {
        "id": rid, "from": "Buddy", "routed_to": target, "content": reply,
    })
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


@core_app.delete("/api/sessions/{session_id}")
async def delete_session(session_id: str, user_id: str = ""):
    """P1.8 — true-forget endpoint.

    Path: DELETE /api/sessions/<session_id>?user_id=<uid>

    Returns immediately with local-only language ("removed_from_active_memory");
    the remote tombstone lands when `drain_pending_tombstones` next runs (boot +
    5-min timer, P1.5).
    """
    if not user_id:
        return JSONResponse(status_code=400, content={"error": "user_id required"})
    try:
        result = memory.delete_session(session_id, user_id)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
    # Best-effort: try draining now too, so a healthy sidecar removes the remote
    # blob without waiting for the next timer tick. Quiet on failure.
    try:
        memory.drain_pending_tombstones(user_id)
    except Exception:
        pass
    return result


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


# Session-start standup (Option 3 + Option 1 honest roster). Each specialist
# announces presence in the war-room (to="Team"), Chief first; Buddy delivers
# the spoken summary in chat (to="User"). NO fabricated specifics — agents
# state capability and ask the user to hand them real work. The same content
# every session is intentional here (templated for instant playback on START;
# 5 real GLM-5 calls would be ~2.5 min). POST-HACKATHON: replace with real
# per-agent calls that recall the previous session's activity (persisted), so
# each standup is unique and references actual context.
_STANDUP_REPORTS = [
    ("Chief", "Team",
     "Standup — I'm holding the priorities queue. Hand me a task or ask me to "
     "plan the day."),
    ("Hawk", "Team",
     "Online and armed. Paste a contract, PR, or diff and I'll lead with the "
     "highest-severity issues I find."),
    ("Radar", "Team",
     "Awake. Tell me a stack or paste a dep list and I'll flag what matters; "
     "I can pull docs on anything you point me at."),
    ("Bounty Hunter", "Team",
     "Ready to hunt. Ask me what hackathons or gigs are live — I pull live "
     "listings from Devpost (real source, not example data)."),
    ("Buddy", "User",
     "Morning Joshua! Whole squad's online and standing by. What are we working "
     "on first?"),
]


@config_app.post("/session-event")
async def session_event(req: Request):
    """Persistence Phase 1 §2 lifecycle contract.

    Payload: {event, session_id, user_id, started_at, ended_at, timestamp}.
    Maintains ACTIVE_SESSIONS so the END summarizer (P1.6) can flush the right
    session's data to the right user's namespace. Tolerates missing fields for
    backward compat with older clients.
    """
    body = await req.json()
    event = body.get("event")
    session_id = body.get("session_id") or ""
    user_id = body.get("user_id") or ""
    started_at = body.get("started_at")
    ended_at = body.get("ended_at")

    if event == "start":
        if session_id:
            ACTIVE_SESSIONS[session_id] = {
                "user_id": user_id,
                "started_at": started_at,
                "ended_at": None,
                "channel_msgs": [],
                "chat_msgs": [],
            }
            # P1.3: route hot-path events to this session's pending log.
            pending_log.set_current(session_id)
            pending_log.append_current("lifecycle", {"event": "start", "user_id": user_id, "started_at": started_at})
            print(f"[session] start sid={session_id[:12]}... uid={user_id[:8]}... started_at={started_at}")
        for frm, to, text in _STANDUP_REPORTS:
            channel.publish(frm, to, text)

    elif event == "end":
        if session_id and session_id in ACTIVE_SESSIONS:
            ACTIVE_SESSIONS[session_id]["ended_at"] = ended_at
            pending_log.append_current("lifecycle", {"event": "end", "ended_at": ended_at})
            print(f"[session] end sid={session_id[:12]}... ended_at={ended_at}")
            # P1.6 will read pending_log.read(session_id) here, summarize, and
            # call pending_log.delete(session_id) on success. For now leave both
            # ACTIVE_SESSIONS entry and pending log intact for inspection.
            pending_log.set_current(None)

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
