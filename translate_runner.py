"""Offline cue translator — runs inside venv-whisperx (ctranslate2 + transformers).

stdin:  {"texts": [...], "src": "ta", "tgt": "hi"}
stdout: one JSON line, {"texts": [...]} or {"error": "..."}

Model family and folder follow the WhisperX cascade: VSCL_AISUBS_NLLB_FAMILY
(nllb | m2m100) and VSCL_AISUBS_NLLB_MODEL.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main() -> None:
    import nllb_translate as nt

    req = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    family = os.environ.get("VSCL_AISUBS_NLLB_FAMILY", "nllb").strip().lower()
    if family not in ("nllb", "m2m100"):
        family = "nllb"
    default_dir = nt.MODEL_DIR_DEFAULT
    if family == "m2m100":
        default_dir = os.path.expanduser("~/.local/share/vlc-ai-subs/m2m100_1.2B-int8")
    model_dir = os.environ.get("VSCL_AISUBS_NLLB_MODEL") or default_dir
    src = nt.lang_code(req.get("src"), family)
    tgt = nt.lang_code(req.get("tgt"), family)
    if not src or not tgt:
        raise RuntimeError(f"{family} has no code for {req.get('src')} -> {req.get('tgt')}")
    translator = nt.try_load_translator(model_dir, family=family)
    if translator is None:
        raise RuntimeError(f"{family} model not found at {model_dir} (run install-nllb-model.sh)")
    texts = req.get("texts") or []
    out = []
    for i in range(0, len(texts), nt.BATCH_SIZE):
        chunk = texts[i:i + nt.BATCH_SIZE]
        idx = [j for j, t in enumerate(chunk) if t.strip()]
        res = translator.translate_batch([chunk[j] for j in idx], src, tgt) if idx else []
        merged = list(chunk)
        for j, t in zip(idx, res):
            merged[j] = t or chunk[j]
        out.extend(merged)
    print(json.dumps({"texts": out}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": str(exc)}), flush=True)
        sys.exit(1)
