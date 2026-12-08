"""Groq backend — Whisper large-v3 on Groq's cloud API (no GPU needed).

The audio is cut into 10-minute mono MP3 chunks with ffmpeg (Groq's free tier
takes files up to 25 MB) and each chunk is sent to Groq. Segment timestamps
come back per chunk and are shifted by the chunk's start time.

Stdlib only (urllib), so it runs under the CLI's own interpreter.

API key: the GROQ_API_KEY environment variable, else the first line of
``groq_key.txt`` in the repo folder (git-ignored). Model: GROQ_WHISPER_MODEL
(default ``whisper-large-v3``; ``whisper-large-v3-turbo`` is faster but cannot
translate).
"""

import glob
import json
import os
import shutil
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from typing import Iterable

from core.audio import choose_audio_stream, ffmpeg_path, list_audio_streams, normalise_language
from core.procs import run_captured

from .base import TranscriptionBackend

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_KEY_FILE = os.path.join(_BASE, "groq_key.txt")
_API = "https://api.groq.com/openai/v1/audio/"
_CHUNK_SECONDS = 600
_DEFAULT_MODEL = "whisper-large-v3"


def api_key() -> str | None:
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if key:
        return key
    try:
        with open(_KEY_FILE, encoding="utf-8") as f:
            key = f.readline().strip()
            return key or None
    except OSError:
        return None


def _multipart(fields: dict, file_path: str) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )
    with open(file_path, "rb") as f:
        data = f.read()
    parts.append(
        (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
         f'filename="{os.path.basename(file_path)}"\r\nContent-Type: audio/mpeg\r\n\r\n').encode()
        + data + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _post(endpoint: str, key: str, fields: dict, file_path: str) -> dict:
    body, ctype = _multipart(fields, file_path)
    for attempt in range(5):
        req = urllib.request.Request(
            _API + endpoint, data=body, method="POST",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": ctype,
                # Groq's edge rejects urllib's default agent with HTTP 403.
                "User-Agent": "vlc-ai-subs/groq",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            if exc.code == 429 and attempt < 4:
                wait = float(exc.headers.get("retry-after") or 10 * (attempt + 1))
                time.sleep(min(wait, 120))
                continue
            if exc.code == 401:
                raise RuntimeError("Groq rejected the API key (401). Check GROQ_API_KEY.") from None
            raise RuntimeError(f"Groq HTTP {exc.code}: {detail}") from None
        except urllib.error.URLError as exc:
            if attempt < 2:
                time.sleep(3)
                continue
            raise RuntimeError(f"Cannot reach Groq: {exc.reason}") from None
    raise RuntimeError("Groq rate limit: too many retries")


class GroqBackend(TranscriptionBackend):
    """Transcribe/translate with Whisper on Groq's API."""

    def __init__(self, key: str) -> None:
        self._key = key

    @classmethod
    def detect(cls) -> "GroqBackend | None":
        key = api_key()
        return cls(key) if key and ffmpeg_path() else None

    def name(self) -> str:
        return "Groq"

    def model_label(self, requested: str, language: str | None = None) -> str | None:
        return os.environ.get("GROQ_WHISPER_MODEL", "").strip() or _DEFAULT_MODEL

    def _split(self, media_path: str, language: str | None, workdir: str) -> list[str]:
        cmd = [ffmpeg_path(), "-y", "-v", "error", "-i", media_path]
        try:
            index, _ = choose_audio_stream(list_audio_streams(media_path), language)
            if index is not None:
                cmd += ["-map", f"0:{int(index)}"]
        except Exception:
            pass  # ffmpeg picks the track
        cmd += ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k",
                "-f", "segment", "-segment_time", str(_CHUNK_SECONDS),
                os.path.join(workdir, "chunk%04d.mp3")]
        proc = run_captured(cmd, timeout=1800)
        chunks = sorted(glob.glob(os.path.join(workdir, "chunk*.mp3")))
        if proc.returncode != 0 or not chunks:
            raise RuntimeError(f"ffmpeg audio split failed: {(proc.stderr or '').strip()[:300]}")
        return chunks

    def transcribe(
        self, media_path: str, model_name: str, language: str | None, task: str
    ) -> Iterable[dict]:
        model = self.model_label(model_name, language)
        lang = normalise_language(language)
        translate = task == "translate" and lang != "en"
        if translate and "turbo" in model:
            model = _DEFAULT_MODEL  # turbo has no translate task
        workdir = tempfile.mkdtemp(prefix="aisubs_groq_")
        try:
            for i, chunk in enumerate(self._split(media_path, language, workdir)):
                offset = i * _CHUNK_SECONDS
                fields = {"model": model, "response_format": "verbose_json", "temperature": "0"}
                if translate:
                    result = _post("translations", self._key, fields, chunk)
                else:
                    if lang:
                        fields["language"] = lang
                    result = _post("transcriptions", self._key, fields, chunk)
                for seg in result.get("segments") or []:
                    text = (seg.get("text") or "").strip()
                    if not text:
                        continue
                    yield {
                        "start": float(seg["start"]) + offset,
                        "end": float(seg["end"]) + offset,
                        "text": text,
                    }
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
