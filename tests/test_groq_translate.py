"""Groq engine + any-language translation (no network: the HTTP calls are faked)."""

import json
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backends.groq_backend as gb  # noqa: E402
import core.translate as tr  # noqa: E402


def _tone(path, seconds=5):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=d={seconds}", path], check=True)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_groq_chunks_shift_timestamps(tmp_path, monkeypatch):
    media = str(tmp_path / "t.wav")
    _tone(media, 5)
    monkeypatch.setattr(gb, "_CHUNK_SECONDS", 2)
    calls = []

    def fake(endpoint, key, fields, path):
        calls.append((endpoint, dict(fields)))
        return {"segments": [{"start": 0.5, "end": 1.5, "text": " hi "}]}

    monkeypatch.setattr(gb, "_post", fake)
    segs = list(gb.GroqBackend("k").transcribe(media, "recommended", "ta", "transcribe"))
    assert [s["start"] for s in segs] == [0.5, 2.5, 4.5]
    assert segs[0]["text"] == "hi"
    assert calls[0][0] == "transcriptions" and calls[0][1]["language"] == "ta"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_groq_translate_uses_large_v3(tmp_path, monkeypatch):
    media = str(tmp_path / "t.wav")
    _tone(media, 1)
    monkeypatch.setenv("GROQ_WHISPER_MODEL", "whisper-large-v3-turbo")
    seen = []
    monkeypatch.setattr(gb, "_post", lambda e, k, f, p: seen.append((e, f["model"])) or {"segments": []})
    list(gb.GroqBackend("k").transcribe(media, "x", "ta", "translate"))
    assert seen == [("translations", "whisper-large-v3")]


def test_groq_key_from_env(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "abc")
    assert gb.api_key() == "abc"


@pytest.mark.parametrize("raw,want", [
    ("", None), ("en", None), ("en-US", None), ("same", None), ("ta", "ta"), ("HI", "hi"),
])
def test_target_language(monkeypatch, raw, want):
    monkeypatch.setenv("VSCL_AISUBS_TARGET_LANG", raw)
    assert tr.target_language() == want


def test_translate_groq_keeps_line_count(monkeypatch):
    def fake_chat(key, model, messages):
        lines = json.loads(messages[1]["content"])["lines"]
        if len(lines) > 1:
            return json.dumps({"lines": lines[:-1]})  # model merged lines
        return json.dumps({"lines": [lines[0].upper()]})

    monkeypatch.setattr(tr, "_chat", fake_chat)
    monkeypatch.setattr(tr, "_groq_key", lambda: "k")
    segs = [{"start": i, "end": i + 1, "text": f"l{i}"} for i in range(3)]
    out, used = tr.translate_segments(segs, "en", "ta", "groq")
    assert used == "groq"
    assert [s["text"] for s in out] == ["L0", "L1", "L2"]
    assert [s["start"] for s in out] == [0, 1, 2]


def test_pick_translator(monkeypatch):
    monkeypatch.delenv("VSCL_AISUBS_TRANSLATOR", raising=False)
    monkeypatch.setattr(tr, "_groq_key", lambda: "k")
    assert tr.pick_translator() == "groq"
    monkeypatch.setattr(tr, "_groq_key", lambda: None)
    assert tr.pick_translator() == "offline"
    monkeypatch.setenv("VSCL_AISUBS_TRANSLATOR", "groq")
    assert tr.pick_translator() == "groq"


def test_offline_needs_source_language():
    with pytest.raises(RuntimeError):
        tr.translate_offline(["x"], None, "ta")
