"""Unit tests for reachy/tts.py — the shared local TTS engine.

piper-tts and real audio devices are NOT available in CI, so the piper voice,
the OS audio player, and the download subprocess are all faked. These cover the
pure logic: emoji scrubbing, model-path resolution, auto-engine fallback, the
piper synth + playback path, cross-platform player selection, and the voice
downloader. They never load an ONNX model or touch an audio device.
"""

from __future__ import annotations

import os
import sys

import pytest

# reachy/ is a sibling of backend/; put it on the path so `import tts` resolves.
_REACHY_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "reachy")
if _REACHY_DIR not in sys.path:
    sys.path.insert(0, _REACHY_DIR)

import tts  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_tts_state():
    """The engine choice + loaded voice are module-level caches; reset around
    every test so order can't leak a resolved engine or a stale voice."""
    tts._resolved_engine = None
    tts._piper_voice = None
    tts._piper_voice_path = None
    yield
    tts._resolved_engine = None
    tts._piper_voice = None
    tts._piper_voice_path = None


class _FakePiperVoice:
    """Records the text it was asked to speak and writes a tiny valid wav so the
    `with wave.open(...)` context can close without raising."""

    def __init__(self):
        self.spoken = []

    def synthesize_wav(self, text, wav_file, **_kw):
        self.spoken.append(text)
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(22050)
        wav_file.writeframes(b"\x00\x00" * 2205)  # ~0.1s of silence


# ── clean_for_speech ──

def test_clean_for_speech_strips_emoji_and_collapses_whitespace():
    out = tts.clean_for_speech("Hawk   shipped  the\nfix 🔥🚀")
    assert "🔥" not in out and "🚀" not in out
    assert out == "Hawk shipped the fix"


def test_clean_for_speech_empty_after_strip():
    assert tts.clean_for_speech("   \n  ") == ""


# ── _resolve_piper_model ──

def test_resolve_model_none_when_absent(monkeypatch, tmp_path):
    monkeypatch.setattr(tts, "PIPER_MODEL", None)
    monkeypatch.setattr(tts, "PIPER_VOICES_DIR", str(tmp_path))
    monkeypatch.setattr(tts, "PIPER_VOICE", "en_US-lessac-medium")
    assert tts._resolve_piper_model() is None


def test_resolve_model_requires_both_onnx_and_json(monkeypatch, tmp_path):
    monkeypatch.setattr(tts, "PIPER_MODEL", None)
    monkeypatch.setattr(tts, "PIPER_VOICES_DIR", str(tmp_path))
    monkeypatch.setattr(tts, "PIPER_VOICE", "en_US-lessac-medium")
    onnx = tmp_path / "en_US-lessac-medium.onnx"
    onnx.write_bytes(b"x")
    # .onnx alone is not enough — the .onnx.json config must be present too.
    assert tts._resolve_piper_model() is None
    (tmp_path / "en_US-lessac-medium.onnx.json").write_text("{}")
    assert tts._resolve_piper_model() == str(onnx)


def test_resolve_model_honors_explicit_override(monkeypatch, tmp_path):
    model = tmp_path / "custom.onnx"
    model.write_bytes(b"x")
    (tmp_path / "custom.onnx.json").write_text("{}")
    monkeypatch.setattr(tts, "PIPER_MODEL", str(model))
    monkeypatch.setattr(tts, "PIPER_VOICES_DIR", str(tmp_path / "nope"))
    monkeypatch.setattr(tts, "PIPER_VOICE", "en_US-lessac-medium")
    assert tts._resolve_piper_model() == str(model)


# ── resolve_engine ──

def test_resolve_engine_passthrough_for_explicit_engines():
    assert tts.resolve_engine("pyttsx3") == "pyttsx3"
    assert tts.resolve_engine("piper") == "piper"


def test_resolve_engine_auto_falls_back_when_piper_not_installed(monkeypatch):
    monkeypatch.setattr(tts, "_piper_importable", lambda: False)
    monkeypatch.setattr(tts, "_resolve_piper_model", lambda: "/tmp/x.onnx")
    assert tts.resolve_engine("auto") == "pyttsx3"


def test_resolve_engine_auto_falls_back_when_no_model(monkeypatch):
    monkeypatch.setattr(tts, "_piper_importable", lambda: True)
    monkeypatch.setattr(tts, "_resolve_piper_model", lambda: None)
    assert tts.resolve_engine("auto") == "pyttsx3"


def test_resolve_engine_auto_picks_piper_when_ready(monkeypatch):
    monkeypatch.setattr(tts, "_piper_importable", lambda: True)
    monkeypatch.setattr(tts, "_resolve_piper_model", lambda: "/tmp/en_US-lessac-medium.onnx")
    assert tts.resolve_engine("auto") == "piper"


def test_resolve_engine_auto_is_cached(monkeypatch):
    monkeypatch.setattr(tts, "_piper_importable", lambda: True)
    monkeypatch.setattr(tts, "_resolve_piper_model", lambda: "/tmp/x.onnx")
    assert tts.resolve_engine("auto") == "piper"
    # Flip the inputs; the cached decision must stand (no per-utterance reprobe).
    monkeypatch.setattr(tts, "_piper_importable", lambda: False)
    assert tts.resolve_engine("auto") == "piper"


# ── speak (piper path) ──

def test_speak_piper_save_path_writes_wav(monkeypatch, tmp_path):
    fake = _FakePiperVoice()
    monkeypatch.setattr(tts, "_get_piper_voice", lambda: fake)
    out = tmp_path / "buddy.wav"
    tts.speak("Hello 🔥 Joshua", engine="piper", save_path=str(out))
    assert out.is_file() and out.stat().st_size > 1000
    # Text was scrubbed of emoji before synthesis.
    assert fake.spoken == ["Hello Joshua"]


def test_speak_piper_no_save_path_plays_and_cleans_temp(monkeypatch):
    fake = _FakePiperVoice()
    monkeypatch.setattr(tts, "_get_piper_voice", lambda: fake)
    played = {}

    def _fake_play(path):
        played["path"] = path
        played["existed_during_play"] = os.path.isfile(path)

    monkeypatch.setattr(tts, "_play_wav", _fake_play)
    tts.speak("ship it", engine="piper")
    assert fake.spoken == ["ship it"]
    assert played["existed_during_play"] is True
    # The temp wav is removed after playback.
    assert not os.path.isfile(played["path"])


def test_speak_empty_text_is_noop(monkeypatch):
    monkeypatch.setattr(tts, "_get_piper_voice", lambda: (_ for _ in ()).throw(AssertionError("must not load")))
    tts.speak("   ", engine="piper")  # no exception, no synth


def test_get_piper_voice_raises_clear_error_when_unresolved(monkeypatch):
    monkeypatch.setattr(tts, "_resolve_piper_model", lambda: None)
    monkeypatch.setattr(tts, "_piper_importable", lambda: False)
    with pytest.raises(RuntimeError, match="piper-tts is not installed"):
        tts._get_piper_voice()


# ── _play_wav (cross-platform player selection) ──

def test_play_wav_linux_prefers_paplay(monkeypatch):
    monkeypatch.setattr(tts.sys, "platform", "linux")
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    ran = {}
    monkeypatch.setattr("subprocess.run", lambda cmd, **kw: ran.setdefault("cmd", cmd))
    tts._play_wav("/tmp/out.wav")
    assert ran["cmd"][0] == "paplay" and ran["cmd"][-1] == "/tmp/out.wav"


def test_play_wav_linux_skips_to_available_player(monkeypatch):
    monkeypatch.setattr(tts.sys, "platform", "linux")
    # Only ffplay is installed; paplay/aplay are missing.
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/ffplay" if name == "ffplay" else None)
    ran = {}
    monkeypatch.setattr("subprocess.run", lambda cmd, **kw: ran.setdefault("cmd", cmd))
    tts._play_wav("/tmp/out.wav")
    assert ran["cmd"][0] == "ffplay"


def test_play_wav_raises_when_no_player(monkeypatch):
    monkeypatch.setattr(tts.sys, "platform", "linux")
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(RuntimeError, match="no audio player"):
        tts._play_wav("/tmp/out.wav")


def test_play_wav_darwin_uses_afplay(monkeypatch):
    monkeypatch.setattr(tts.sys, "platform", "darwin")
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    ran = {}
    monkeypatch.setattr("subprocess.run", lambda cmd, **kw: ran.setdefault("cmd", cmd))
    tts._play_wav("/tmp/out.wav")
    assert ran["cmd"] == ["afplay", "/tmp/out.wav"]


def test_play_wav_bounds_player_with_timeout(monkeypatch):
    # A wedged player must not run unbounded — the subprocess call carries a timeout
    # so it can't pin the backend's Reachy control lock forever.
    monkeypatch.setattr(tts.sys, "platform", "linux")
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    seen = {}
    monkeypatch.setattr("subprocess.run", lambda cmd, **kw: seen.update(kw))
    tts._play_wav("/tmp/out.wav")
    assert seen.get("timeout") == tts._PLAYBACK_TIMEOUT_SEC


def test_play_wav_propagates_player_timeout(monkeypatch):
    # If the player hangs past the bound, TimeoutExpired surfaces (so the caller's
    # worker thread finishes and the control lock is released) rather than hanging.
    import subprocess as _sp
    monkeypatch.setattr(tts.sys, "platform", "linux")
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")

    def _hang(cmd, **kw):
        raise _sp.TimeoutExpired(cmd, kw.get("timeout"))

    monkeypatch.setattr("subprocess.run", _hang)
    with pytest.raises(_sp.TimeoutExpired):
        tts._play_wav("/tmp/out.wav")


# ── download_voice ──

def test_download_voice_errors_when_piper_missing(monkeypatch):
    monkeypatch.setattr(tts, "_piper_importable", lambda: False)
    assert tts.download_voice("en_US-lessac-medium") == 1


def test_download_voice_success(monkeypatch, tmp_path):
    monkeypatch.setattr(tts, "_piper_importable", lambda: True)
    monkeypatch.setattr(tts, "PIPER_VOICES_DIR", str(tmp_path))

    def _fake_run(cmd, **kw):
        # Simulate the downloader writing both voice files into --data-dir.
        (tmp_path / "en_US-lessac-medium.onnx").write_bytes(b"x")
        (tmp_path / "en_US-lessac-medium.onnx.json").write_text("{}")
        return None

    monkeypatch.setattr("subprocess.run", _fake_run)
    assert tts.download_voice("en_US-lessac-medium") == 0


def test_download_voice_fails_when_json_missing(monkeypatch, tmp_path):
    # Only the .onnx lands (no config) — the resolver needs both, so this must NOT
    # report success (else `auto` would keep silently using pyttsx3).
    monkeypatch.setattr(tts, "_piper_importable", lambda: True)
    monkeypatch.setattr(tts, "PIPER_VOICES_DIR", str(tmp_path))

    def _onnx_only(cmd, **kw):
        (tmp_path / "en_US-lessac-medium.onnx").write_bytes(b"x")
        return None

    monkeypatch.setattr("subprocess.run", _onnx_only)
    assert tts.download_voice("en_US-lessac-medium") == 2


def test_download_voice_reports_failed_subprocess(monkeypatch, tmp_path):
    import subprocess as _sp
    monkeypatch.setattr(tts, "_piper_importable", lambda: True)
    monkeypatch.setattr(tts, "PIPER_VOICES_DIR", str(tmp_path))

    def _boom(cmd, **kw):
        raise _sp.CalledProcessError(7, cmd)

    monkeypatch.setattr("subprocess.run", _boom)
    assert tts.download_voice("en_US-lessac-medium") == 7
