"""Detachable voice adapter for Buddies-on-Reachy (3C: TTS out).

This is a STANDALONE process — it talks to the backend over HTTP exactly like the
web frontend does, so the backend + webapp run fine without it (detachable, per
the product model: webapp is the product, voice/robot is an optional peripheral).

It does NOT need the Reachy hardware or the MuJoCo sim — TTS plays through the
host's default audio device. The sim is only for motion (3F).

Voice engines (--engine, default auto):
    piper    local neural TTS, natural, offline, keyless. Needs `pip install
             piper-tts` + a downloaded voice (see --download-voice). Preferred.
    pyttsx3  the built-in OS voice (Windows SAPI5): zero install, more robotic.
    auto     piper when a voice model is installed, else pyttsx3.
0G has no TTS model, so the voice stays local on this machine either way.

Modes:
    python reachy/voice.py --download-voice   fetch a piper voice into reachy/voices/ and exit
    python reachy/voice.py --selftest         render a sample line to wav (no ears needed)
    python reachy/voice.py                    typed conversation loop -> Buddy speaks replies
    python reachy/voice.py --listen-feed      also speak Buddy's proactive feed messages

STT (mic input) is wired in 3D; for now input is typed (the locked P0 fallback).
"""

import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.error
import urllib.parse
import uuid

from reachy_adapter import ReachyBody
# Shared local TTS engine (piper / pyttsx3), also used by backend/api.py's "Say".
from tts import speak, resolve_engine, download_voice, PIPER_VOICE

CORE = "http://localhost:3000"
CONFIG = "http://localhost:3001"
DEVICE_TOKEN = os.environ.get("BUDDIES_REACHY_DEVICE_TOKEN", "")

# 0G Whisper STT config (optional). If unset, STT falls back to local
# faster-whisper, and if that's absent too, to typed input.
OG_STT_KEY = os.environ.get("OG_STT_KEY")
OG_STT_BASE_URL = os.environ.get("OG_STT_BASE_URL")
OG_STT_MODEL = os.environ.get("OG_STT_MODEL", "openai/whisper-large-v3")
_SAMPLE_RATE = 16000


# TTS lives in tts.py (speak / resolve_engine / download_voice, imported above) so
# the backend's "Say" control panel shares the exact same engine path.


# ── Backend HTTP (same API the web frontend uses) ──

def _post(url: str, body: dict) -> dict:
    if not DEVICE_TOKEN:
        raise RuntimeError("BUDDIES_REACHY_DEVICE_TOKEN is required")
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {DEVICE_TOKEN}",
        },
        method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def _get(url: str):
    if not DEVICE_TOKEN:
        raise RuntimeError("BUDDIES_REACHY_DEVICE_TOKEN is required")
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {DEVICE_TOKEN}"}, method="GET")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def ensure_session() -> str:
    res = _post(f"{CORE}/api/messaging/sessions", {"agentId": "buddy"})
    return res.get("sessionId") or res.get("data", {}).get("sessionId")


def ask_buddy(session_id: str, text: str) -> tuple[str, str, str]:
    try:
        res = _post(f"{CORE}/api/messaging/sessions/{session_id}/messages",
                    {"content": text, "transport": "http"})
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        session_id = ensure_session()
        res = _post(f"{CORE}/api/messaging/sessions/{session_id}/messages",
                    {"content": text, "transport": "http"})
    ar = res.get("agentResponse") or {}
    return ar.get("text", ""), ar.get("routedTo", "Buddy"), session_id


# ── STT (3D): record mic -> transcribe via 0G Whisper or local faster-whisper ──

def _record_until_enter(max_sec: int = 15) -> str | None:
    """Record from the default mic until Enter (or max_sec), write a 16k mono wav,
    return its path. Returns None if sounddevice/numpy aren't installed."""
    try:
        import sounddevice as sd
        import numpy as np
    except Exception:
        print("[mic] sounddevice/numpy not installed — falling back to typing")
        return None
    import threading
    import wave

    print("[mic] recording... speak, then press Enter to stop")
    frames = []
    stop = threading.Event()
    threading.Thread(target=lambda: (input(), stop.set()), daemon=True).start()
    with sd.InputStream(samplerate=_SAMPLE_RATE, channels=1, dtype="int16") as stream:
        while not stop.is_set() and len(frames) * 1024 / _SAMPLE_RATE < max_sec:
            data, _ = stream.read(1024)
            frames.append(data)
    if not frames:
        return None
    audio = np.concatenate(frames)
    path = os.path.join(os.path.dirname(__file__), "_stt_capture.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_SAMPLE_RATE)
        w.writeframes(audio.tobytes())
    return path


def _transcribe(wav_path: str) -> str:
    """0G Whisper if OG_STT_* is set, else local faster-whisper, else ''."""
    if OG_STT_KEY and OG_STT_BASE_URL:
        from openai import OpenAI
        client = OpenAI(base_url=OG_STT_BASE_URL, api_key=OG_STT_KEY, max_retries=0)
        with open(wav_path, "rb") as f:
            tr = client.audio.transcriptions.create(model=OG_STT_MODEL, file=f)
        return (getattr(tr, "text", "") or "").strip()
    try:
        from faster_whisper import WhisperModel
        model = WhisperModel("base.en", device="cpu", compute_type="int8")
        segments, _ = model.transcribe(wav_path)
        return " ".join(s.text for s in segments).strip()
    except Exception:
        print("[stt] no 0G Whisper creds and faster-whisper unavailable — type instead")
        return ""


# ── Input: STT when enabled (with typed fallback), else typed ──

def listen(use_stt: bool = False) -> str:
    if use_stt:
        input("you (press Enter to start talking)> ")
        wav = _record_until_enter()
        if wav:
            text = _transcribe(wav)
            if text:
                print(f"you (heard)> {text}")
                return text
        print("[stt] nothing transcribed — type it")
    return input("you> ").strip()


# ── Loops ──

def conversation_loop(engine: str, body: ReachyBody, use_stt: bool = False) -> None:
    session = ensure_session()
    mode = "speak (STT)" if use_stt else "type"
    print(f"[voice] session {session} — {mode} to talk to Buddy, Ctrl-C to quit")
    while True:
        try:
            text = listen(use_stt=use_stt)
        except (EOFError, KeyboardInterrupt):
            print("\n[voice] bye")
            return
        if not text:
            continue
        body.thinking_idle()                       # bob while the model thinks
        reply, routed_to, session = ask_buddy(session, text)
        if routed_to and routed_to != "Buddy":
            body.relay_quote(routed_to)            # 'channel' the specialist, then Buddy
        else:
            body.play_pose("Buddy")
        print(f"Buddy> {reply}")
        speak(reply, engine=engine)


def feed_poller(engine: str, body: ReachyBody) -> None:
    """Speak Buddy's proactive messages (break nudges, CRITICAL announcements)."""
    since_seq = 0
    feed_epoch = ""
    print("[voice] listening to the team feed for Buddy's proactive messages")
    while True:
        try:
            query = urllib.parse.urlencode({"since_seq": since_seq, "feed_epoch": feed_epoch})
            payload = _get(f"{CORE}/api/reachy/feed?{query}")
        except Exception:
            time.sleep(3)
            continue
        new_epoch = payload.get("feed_epoch", "")
        if feed_epoch and new_epoch != feed_epoch:
            print("[voice] backend restarted; feed cursor reset")
        if payload.get("gap_detected"):
            print("[voice] feed history gap detected; some proactive messages expired")
        feed_epoch = new_epoch
        since_seq = int(payload.get("next_since_seq") or since_seq)
        for msg in payload.get("messages") or []:
            if msg.get("from") == "Buddy" and msg.get("to") == "User":
                print(f"Buddy (proactive)> {msg.get('content')}")
                body.play_pose("Buddy")
                speak(msg.get("content", ""), engine=engine)
        time.sleep(3)


def selftest(engine: str) -> int:
    """Render a sample Buddy line to wav and report — verifies the engine without ears."""
    import os
    eng = resolve_engine(engine)
    sample = "Hey Joshua, the team is online. Hawk just finished a security pass. What are we working on?"
    out = os.path.join(os.path.dirname(__file__), "buddy_selftest.wav")
    try:
        speak(sample, engine=eng, save_path=out)
    except Exception as e:
        print(f"[selftest] FAILED to render with {eng}: {e}", file=sys.stderr)
        return 1
    size = os.path.getsize(out) if os.path.exists(out) else 0
    if size < 1000:
        print(f"[selftest] wav too small ({size} bytes); {eng} likely produced no audio", file=sys.stderr)
        return 2
    print(f"[selftest] OK, {eng} rendered {size} bytes to {out}. Play it to confirm Buddy's voice.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default="auto", choices=["auto", "pyttsx3", "piper"],
                    help="TTS engine; auto = piper if a voice model is installed, else pyttsx3 (default: auto)")
    ap.add_argument("--download-voice", nargs="?", const=PIPER_VOICE, metavar="VOICE_NAME",
                    help=f"download a piper voice into reachy/voices/ and exit (default: {PIPER_VOICE})")
    ap.add_argument("--selftest", action="store_true", help="render a sample line to wav and exit")
    ap.add_argument("--listen-feed", action="store_true", help="speak Buddy's proactive feed messages instead of the conversation loop")
    ap.add_argument("--stt", action="store_true", help="talk to Buddy by voice (mic + Whisper); falls back to typing")
    args = ap.parse_args()

    if args.download_voice:
        sys.exit(download_voice(args.download_voice))

    if args.selftest:
        sys.exit(selftest(args.engine))

    # ReachyBody no-ops if the SDK/sim isn't present, so this is safe either way.
    with ReachyBody() as body:
        if args.listen_feed:
            feed_poller(args.engine, body)
        else:
            conversation_loop(args.engine, body, use_stt=args.stt)
