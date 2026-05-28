"""Detachable voice adapter for Buddies-on-Reachy (3C: TTS out).

This is a STANDALONE process — it talks to the backend over HTTP exactly like the
web frontend does, so the backend + webapp run fine without it (detachable, per
the product model: webapp is the product, voice/robot is an optional peripheral).

It does NOT need the Reachy hardware or the MuJoCo sim — TTS plays through the
host's default audio device. The sim is only for motion (3F). On Windows,
pyttsx3 uses the built-in SAPI5 voice (no install, no model download).

Modes:
    python reachy/voice.py --selftest        render a sample line to wav (no ears needed)
    python reachy/voice.py                    typed conversation loop -> Buddy speaks replies
    python reachy/voice.py --listen-feed      also speak Buddy's proactive feed messages

STT (mic input) is wired in 3D; for now input is typed (the locked P0 fallback).
"""

import argparse
import json
import re
import sys
import time
import urllib.request
import uuid

from reachy_adapter import ReachyBody

CORE = "http://localhost:3000"
CONFIG = "http://localhost:3001"

# Strip emoji / pictographs so TTS never reads "fire emoji" etc. Buddy's voice
# prompt converts most to cues, but this is the belt-and-suspenders pass.
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F02F←-⇿⬀-⯿️]",
    flags=re.UNICODE,
)


def clean_for_speech(text: str) -> str:
    text = _EMOJI_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


# ── TTS engines (lazy-imported so the module loads without them) ──

def speak(text: str, engine: str = "pyttsx3", save_path: str | None = None) -> None:
    text = clean_for_speech(text)
    if not text:
        return
    if engine == "pyttsx3":
        import pyttsx3
        eng = pyttsx3.init()
        eng.setProperty("rate", 175)
        if save_path:
            eng.save_to_file(text, save_path)
        else:
            eng.say(text)
        eng.runAndWait()
        try:
            eng.stop()
        except Exception:
            pass
    elif engine == "piper":
        # Quality upgrade: piper-tts CLI must be installed + a voice model present.
        import subprocess
        out = save_path or "buddy.wav"
        subprocess.run(["piper", "--output_file", out], input=text.encode(), check=True)
        if not save_path:
            _play_wav(out)
    else:
        raise ValueError(f"unknown TTS engine: {engine}")


def _play_wav(path: str) -> None:
    if sys.platform == "win32":
        import winsound
        winsound.PlaySound(path, winsound.SND_FILENAME)


# ── Backend HTTP (same API the web frontend uses) ──

def _post(url: str, body: dict) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def _get(url: str):
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read().decode())


def ensure_session() -> str:
    user_id = f"voice-{uuid.uuid4().hex[:8]}"
    res = _post(f"{CORE}/api/messaging/sessions", {"agentId": "buddy", "userId": user_id})
    return res.get("sessionId") or res.get("data", {}).get("sessionId")


def ask_buddy(session_id: str, text: str) -> tuple[str, str]:
    res = _post(f"{CORE}/api/messaging/sessions/{session_id}/messages",
                {"content": text, "transport": "http"})
    ar = res.get("agentResponse") or {}
    return ar.get("text", ""), ar.get("routedTo", "Buddy")


# ── Input (STT hook for 3D; typed for now) ──

def listen() -> str:
    return input("you> ").strip()


# ── Loops ──

def conversation_loop(engine: str, body: ReachyBody) -> None:
    session = ensure_session()
    print(f"[voice] session {session} — type to talk to Buddy, Ctrl-C to quit")
    while True:
        try:
            text = listen()
        except (EOFError, KeyboardInterrupt):
            print("\n[voice] bye")
            return
        if not text:
            continue
        body.thinking_idle()                       # bob while the model thinks
        reply, routed_to = ask_buddy(session, text)
        if routed_to and routed_to != "Buddy":
            body.relay_quote(routed_to)            # 'channel' the specialist, then Buddy
        else:
            body.play_pose("Buddy")
        print(f"Buddy> {reply}")
        speak(reply, engine=engine)


def feed_poller(engine: str, body: ReachyBody) -> None:
    """Speak Buddy's proactive messages (break nudges, CRITICAL announcements)."""
    spoken: set[str] = set()
    print("[voice] listening to the team feed for Buddy's proactive messages")
    while True:
        try:
            feed = _get(f"{CONFIG}/autonomous-messages")
        except Exception:
            time.sleep(3)
            continue
        for msg in feed:
            mid = msg.get("id")
            if mid in spoken:
                continue
            spoken.add(mid)
            if msg.get("from") == "Buddy" and msg.get("to") == "User":
                print(f"Buddy (proactive)> {msg.get('content')}")
                body.play_pose("Buddy")
                speak(msg.get("content", ""), engine=engine)
        time.sleep(3)


def selftest(engine: str) -> int:
    """Render a sample Buddy line to wav and report — verifies the engine without ears."""
    import os
    sample = "Hey Joshua, the team is online. Hawk just finished a security pass. What are we working on?"
    out = os.path.join(os.path.dirname(__file__), "buddy_selftest.wav")
    try:
        speak(sample, engine=engine, save_path=out)
    except Exception as e:
        print(f"[selftest] FAILED to render: {e}", file=sys.stderr)
        return 1
    size = os.path.getsize(out) if os.path.exists(out) else 0
    if size < 1000:
        print(f"[selftest] wav too small ({size} bytes) — engine likely produced no audio", file=sys.stderr)
        return 2
    print(f"[selftest] OK — rendered {size} bytes to {out}. Play it to confirm Buddy's voice.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default="pyttsx3", choices=["pyttsx3", "piper"])
    ap.add_argument("--selftest", action="store_true", help="render a sample line to wav and exit")
    ap.add_argument("--listen-feed", action="store_true", help="speak Buddy's proactive feed messages instead of the typed loop")
    args = ap.parse_args()

    if args.selftest:
        sys.exit(selftest(args.engine))

    # ReachyBody no-ops if the SDK/sim isn't present, so this is safe either way.
    with ReachyBody() as body:
        if args.listen_feed:
            feed_poller(args.engine, body)
        else:
            conversation_loop(args.engine, body)
