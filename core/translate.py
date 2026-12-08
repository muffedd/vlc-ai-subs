"""Translate finished subtitle cues into any target language.

Used when the task is ``translate`` and the target (VSCL_AISUBS_TARGET_LANG) is
not English: the engine transcribes in the spoken language, then this module
translates each cue's text. Timestamps never change.

Translators (VSCL_AISUBS_TRANSLATOR):
  auto     Groq when a key is set, else offline (default)
  groq     an LLM on Groq's cloud API (GROQ_TRANSLATE_MODEL, default
           openai/gpt-oss-120b). Stdlib only.
  offline  NLLB-200 / M2M-100 on this computer, run in venv-whisperx through
           translate_runner.py (needs the model from install-nllb-model.sh or
           install-m2m-model.sh, and a known spoken language).
"""

import json
import os
import subprocess
import time
import urllib.error
import urllib.request

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_RUNNER = os.path.join(_BASE, "translate_runner.py")
_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
BATCH = 30

LANG_NAMES = {
    "en": "English", "ta": "Tamil", "hi": "Hindi", "te": "Telugu", "ml": "Malayalam",
    "kn": "Kannada", "bn": "Bengali", "mr": "Marathi", "gu": "Gujarati", "pa": "Punjabi",
    "ur": "Urdu", "or": "Odia", "si": "Sinhala", "ne": "Nepali", "es": "Spanish",
    "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese", "ru": "Russian",
    "ar": "Arabic", "tr": "Turkish", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
    "id": "Indonesian", "ms": "Malay", "th": "Thai", "vi": "Vietnamese", "nl": "Dutch",
    "pl": "Polish", "uk": "Ukrainian", "sv": "Swedish", "fa": "Persian", "he": "Hebrew",
    "sw": "Swahili", "fil": "Filipino", "tl": "Filipino",
}


def lang_name(code: str | None) -> str:
    if not code:
        return "the original language"
    base = code.lower().split("-")[0]
    return LANG_NAMES.get(base, code)


def target_language() -> str | None:
    """VSCL_AISUBS_TARGET_LANG as a base code, or None when unset/English/'same'."""
    raw = os.environ.get("VSCL_AISUBS_TARGET_LANG", "").strip().lower().replace("_", "-")
    if not raw or raw in ("en", "same", "auto") or raw.startswith("en-"):
        return None
    return raw


def _groq_key() -> str | None:
    from backends.groq_backend import api_key
    return api_key()


def pick_translator() -> str:
    choice = os.environ.get("VSCL_AISUBS_TRANSLATOR", "auto").strip().lower()
    if choice in ("groq", "offline"):
        return choice
    return "groq" if _groq_key() else "offline"


# ── Groq LLM ───────────────────────────────────────────────────────────────

def _chat(key: str, model: str, messages: list) -> str:
    body = {"model": model, "messages": messages, "temperature": 0.2,
            "response_format": {"type": "json_object"}}
    if "gpt-oss" in model:
        body["reasoning_effort"] = "low"
    data = json.dumps(body).encode("utf-8")
    for attempt in range(5):
        req = urllib.request.Request(_CHAT_URL, data=data, method="POST", headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json",
            "User-Agent": "vlc-ai-subs/translate"})
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                return json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            if exc.code == 429 and attempt < 4:
                time.sleep(min(float(exc.headers.get("retry-after") or 10 * (attempt + 1)), 120))
                continue
            if exc.code == 401:
                raise RuntimeError("Groq rejected the API key (401)") from None
            raise RuntimeError(f"Groq HTTP {exc.code}: {detail}") from None
        except urllib.error.URLError as exc:
            if attempt < 2:
                time.sleep(3)
                continue
            raise RuntimeError(f"Cannot reach Groq: {exc.reason}") from None
    raise RuntimeError("Groq rate limit: too many retries")


def _groq_batch(key: str, model: str, lines: list, src: str | None, tgt: str) -> list:
    system = (
        "You translate video subtitles. Translate every line from "
        f"{lang_name(src)} into {lang_name(tgt)}. Keep the same number of lines, "
        "in the same order; never merge or split lines. Keep names, numbers and "
        "brand names as they are. Use natural, everyday spoken words, short like "
        'subtitles. Reply with JSON only: {"lines": ["...", "..."]}'
    )
    user = json.dumps({"lines": lines}, ensure_ascii=False)
    out = json.loads(_chat(key, model, [{"role": "system", "content": system},
                                         {"role": "user", "content": user}]))
    result = out.get("lines") if isinstance(out, dict) else None
    if not isinstance(result, list) or len(result) != len(lines):
        raise ValueError("line count mismatch")
    return [str(x).strip() for x in result]


def translate_groq(texts: list, src: str | None, tgt: str) -> list:
    key = _groq_key()
    if not key:
        raise RuntimeError("No Groq API key (set GROQ_API_KEY or groq_key.txt)")
    model = os.environ.get("GROQ_TRANSLATE_MODEL", "").strip() or DEFAULT_GROQ_MODEL
    out: list = []
    for start in range(0, len(texts), BATCH):
        chunk = texts[start:start + BATCH]
        try:
            out.extend(_groq_batch(key, model, chunk, src, tgt))
        except ValueError:
            # Model merged/split lines: retry one by one so cues keep their timing.
            for line in chunk:
                try:
                    out.extend(_groq_batch(key, model, [line], src, tgt))
                except ValueError:
                    out.append(line)
    return out


# ── Offline NLLB / M2M ─────────────────────────────────────────────────────

def translate_offline(texts: list, src: str | None, tgt: str) -> list:
    if not src:
        raise RuntimeError("Offline translation needs the spoken language set (not auto)")
    from backends.whisperx_backend import _PYTHON
    if not _PYTHON:
        raise RuntimeError("Offline translation needs venv-whisperx (run setup)")
    payload = json.dumps({"texts": texts, "src": src, "tgt": tgt}, ensure_ascii=False)
    proc = subprocess.run([_PYTHON, "-u", _RUNNER], input=payload.encode("utf-8"),
                          capture_output=True, timeout=3600)
    lines = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    try:
        result = json.loads(lines[-1]) if lines else {}
    except ValueError:
        result = {}
    if proc.returncode != 0 or "texts" not in result:
        msg = result.get("error") or proc.stderr.decode("utf-8", "replace").strip()[-300:]
        raise RuntimeError(f"Offline translation failed: {msg}")
    return result["texts"]


def translate_segments(segments: list, src: str | None, tgt: str,
                       translator: str | None = None) -> tuple[list, str]:
    """Return (segments with translated text, translator used)."""
    translator = translator or pick_translator()
    texts = [s.get("text", "") for s in segments]
    fn = translate_groq if translator == "groq" else translate_offline
    translated = fn(texts, src, tgt)
    if len(translated) != len(segments):
        raise RuntimeError("translator returned a different number of lines")
    out = []
    for seg, text in zip(segments, translated):
        out.append({**seg, "text": text or seg.get("text", "")})
    return out, translator
