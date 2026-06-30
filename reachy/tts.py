"""Local text-to-speech for Buddy's voice — shared by the standalone voice
process (reachy/voice.py) and the backend's REACHY control panel "Say" button
(backend/api.py). No bring-your-own-key, no network: 0G has no TTS model, so
Buddy's voice runs entirely on the machine driving the robot.

Two engines:
    piper    local neural TTS (PiperVoice + a downloaded .onnx voice) — natural,
             offline, the quality path. Preferred when installed.
    pyttsx3  the built-in OS voice (Windows SAPI5) — zero install, more robotic.
auto resolves to piper when a voice model is present, else pyttsx3.

Everything piper-related is lazy-imported so this module loads (and the pyttsx3
path works) on a machine without piper-tts installed.
"""

from __future__ import annotations

import os
import re
import sys

# ── Piper neural TTS config ──
# Voices are a pair of files: <name>.onnx + <name>.onnx.json. Download them with
# `python reachy/voice.py --download-voice`; they live in reachy/voices/ (gitignored,
# ~60MB each).
_REACHY_DIR = os.path.dirname(os.path.abspath(__file__))
PIPER_VOICES_DIR = os.environ.get("BUDDIES_PIPER_VOICES_DIR") or os.path.join(_REACHY_DIR, "voices")
PIPER_VOICE = os.environ.get("BUDDIES_PIPER_VOICE", "en_US-lessac-medium")
PIPER_MODEL = os.environ.get("BUDDIES_PIPER_MODEL")  # explicit .onnx path, overrides the name lookup

# Safety bound on the OS audio-player subprocess (mac/linux). NOT a playback SLA:
# real speech of any realistic length finishes well under this (the backend "Say"
# caps text at 500 chars ~= 30s of audio). It exists so a wedged player can't hold
# the backend's Reachy control single-flight lock forever (the lock releases only
# when the worker thread finishes — see _run_reachy_control).
_PLAYBACK_TIMEOUT_SEC = 120

# Strip emoji / pictographs so TTS never reads "fire emoji" etc. Buddy's voice
# prompt converts most to cues, but this is the belt-and-suspenders pass.
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F02F←-⇿⬀-⯿️]",
    flags=re.UNICODE,
)


def clean_for_speech(text: str) -> str:
    text = _EMOJI_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _piper_importable() -> bool:
    import importlib.util
    return importlib.util.find_spec("piper") is not None


def _resolve_piper_model() -> str | None:
    """Path to a usable piper .onnx (with its .onnx.json config alongside), or None.
    Checks the explicit BUDDIES_PIPER_MODEL override first, then <voices>/<name>.onnx."""
    candidates = []
    if PIPER_MODEL:
        candidates.append(PIPER_MODEL)
    candidates.append(os.path.join(PIPER_VOICES_DIR, f"{PIPER_VOICE}.onnx"))
    for path in candidates:
        if os.path.isfile(path) and os.path.isfile(path + ".json"):
            return path
    return None


def _piper_missing_msg() -> str:
    if not _piper_importable():
        return ("piper-tts is not installed. Run `pip install piper-tts`, then "
                "`python reachy/voice.py --download-voice`")
    return (f"no piper voice model found (looked for {PIPER_VOICE}.onnx in {PIPER_VOICES_DIR}). "
            "Run `python reachy/voice.py --download-voice` to fetch one.")


# Loaded PiperVoice is reused across utterances; loading the ONNX model on every
# speak() call costs ~1s, so cache it keyed by the resolved model path.
_piper_voice = None
_piper_voice_path = None


def _get_piper_voice():
    global _piper_voice, _piper_voice_path
    model = _resolve_piper_model()
    if not model:
        raise RuntimeError(_piper_missing_msg())
    if _piper_voice is not None and _piper_voice_path == model:
        return _piper_voice
    from piper import PiperVoice
    _piper_voice = PiperVoice.load(model)
    _piper_voice_path = model
    return _piper_voice


# auto -> piper when both the package and a voice model are present, else pyttsx3.
# Resolved once and cached so the choice (and the reason) is logged a single time.
_resolved_engine: str | None = None


def resolve_engine(engine: str) -> str:
    global _resolved_engine
    if engine != "auto":
        return engine
    if _resolved_engine is not None:
        return _resolved_engine
    if _piper_importable() and _resolve_piper_model() is not None:
        _resolved_engine = "piper"
        print(f"[voice] piper neural TTS ({PIPER_VOICE})")
    else:
        _resolved_engine = "pyttsx3"
        why = "piper-tts not installed" if not _piper_importable() else f"no voice model in {PIPER_VOICES_DIR}"
        print(f"[voice] pyttsx3/SAPI5 voice ({why}); "
              "run `python reachy/voice.py --download-voice` for the neural voice")
    return _resolved_engine


def speak(text: str, engine: str = "auto", save_path: str | None = None) -> None:
    text = clean_for_speech(text)
    if not text:
        return
    engine = resolve_engine(engine)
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
        import wave
        voice = _get_piper_voice()
        if save_path:
            with wave.open(save_path, "wb") as wav_file:
                voice.synthesize_wav(text, wav_file)
            return
        # No save_path: render to a temp wav, play it, then clean up.
        import tempfile
        fd, tmp = tempfile.mkstemp(suffix=".wav", prefix="buddy_tts_")
        os.close(fd)
        try:
            with wave.open(tmp, "wb") as wav_file:
                voice.synthesize_wav(text, wav_file)
            _play_wav(tmp)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    else:
        raise ValueError(f"unknown TTS engine: {engine}")


def _play_wav(path: str) -> None:
    """Play a wav file on the host's default audio device, cross-platform."""
    if sys.platform == "win32":
        import winsound
        winsound.PlaySound(path, winsound.SND_FILENAME)
        return
    import shutil
    import subprocess
    if sys.platform == "darwin":
        candidates = [["afplay", path]]
    else:
        candidates = [["paplay", path], ["aplay", "-q", path],
                      ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", path]]
    for cmd in candidates:
        if shutil.which(cmd[0]):
            # timeout so a wedged player can't pin the backend's control lock forever.
            subprocess.run(cmd, check=True, timeout=_PLAYBACK_TIMEOUT_SEC)
            return
    raise RuntimeError(
        f"no audio player found to play {path}; install one "
        "(Linux: paplay/aplay/ffplay; macOS afplay is built in)"
    )


def download_voice(name: str) -> int:
    """Fetch a piper voice (<name>.onnx + .onnx.json) into reachy/voices/."""
    if not _piper_importable():
        print("[voice] piper-tts not installed; run: pip install piper-tts", file=sys.stderr)
        return 1
    import subprocess
    os.makedirs(PIPER_VOICES_DIR, exist_ok=True)
    print(f"[voice] downloading piper voice '{name}' into {PIPER_VOICES_DIR} ...")
    try:
        subprocess.run(
            [sys.executable, "-m", "piper.download_voices", name, "--data-dir", PIPER_VOICES_DIR],
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        print(f"[voice] download failed (exit {exc.returncode})", file=sys.stderr)
        return exc.returncode or 1
    # A voice is BOTH files; the resolver needs the .onnx.json too, so only report
    # success when both landed (else `auto` would still silently fall back to pyttsx3).
    model = os.path.join(PIPER_VOICES_DIR, f"{name}.onnx")
    config = model + ".json"
    if os.path.isfile(model) and os.path.isfile(config):
        print(f"[voice] OK, {name} ready. Run with --engine piper (or just --engine auto).")
        return 0
    missing = model if not os.path.isfile(model) else config
    print(f"[voice] download incomplete: {missing} was not produced", file=sys.stderr)
    return 2
