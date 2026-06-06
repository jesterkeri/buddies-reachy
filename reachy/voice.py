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
import os
import re
import sys
import time
import urllib.request
import urllib.error
import urllib.parse
import uuid

from reachy_adapter import ReachyBody

CORE = "http://localhost:3000"
CONFIG = "http://localhost:3001"
DEVICE_TOKEN = os.environ.get("BUDDIES_REACHY_DEVICE_TOKEN", "")

# 0G Whisper STT config (optional). If unset, STT falls back to local
# faster-whisper, and if that's absent too, to typed input.
OG_STT_KEY = os.environ.get("OG_STT_KEY")
OG_STT_BASE_URL = os.environ.get("OG_STT_BASE_URL")
OG_STT_MODEL = os.environ.get("OG_STT_MODEL", "openai/whisper-large-v3")
_SAMPLE_RATE = 16000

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
    ap.add_argument("--listen-feed", action="store_true", help="speak Buddy's proactive feed messages instead of the conversation loop")
    ap.add_argument("--stt", action="store_true", help="talk to Buddy by voice (mic + Whisper); falls back to typing")
    args = ap.parse_args()

    if args.selftest:
        sys.exit(selftest(args.engine))

    # ReachyBody no-ops if the SDK/sim isn't present, so this is safe either way.
    with ReachyBody() as body:
        if args.listen_feed:
            feed_poller(args.engine, body)
        else:
            conversation_loop(args.engine, body, use_stt=args.stt)
