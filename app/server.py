"""AI Subtitles — a simple local web app around aisubs_whisper.py.

Run:  python app/server.py      (or double-click "Start AI Subtitles.bat")
It opens http://127.0.0.1:8765 in your browser. Everything stays on this
computer except what the online (Groq) engine sends to Groq.

Stdlib only. One job at a time.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(APP_DIR)
STATIC = os.path.join(APP_DIR, "static")
CLI = os.path.join(ROOT, "aisubs_whisper.py")
KEY_FILE = os.path.join(ROOT, "groq_key.txt")
PORT = int(os.environ.get("AISUBS_APP_PORT", "8765"))
UPLOAD_DIR = os.path.join(os.path.expanduser("~"), "Videos", "AI Subtitles")
VIDEO_EXT = (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".flv",
             ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus")

sys.path.insert(0, ROOT)

JOB = {"state": "idle"}
JOB_LOCK = threading.Lock()


# ── helpers ────────────────────────────────────────────────────────────────

def groq_key_set() -> bool:
    if os.environ.get("GROQ_API_KEY", "").strip():
        return True
    try:
        with open(KEY_FILE, encoding="utf-8") as f:
            return bool(f.readline().strip())
    except OSError:
        return False


def local_engine_ready() -> bool:
    try:
        from backends import resolve_backend
        resolve_backend("auto")
        return True
    except Exception:
        return False


def media_duration(path: str) -> float:
    probe = shutil.which("ffprobe")
    if not probe:
        return 0.0
    try:
        out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", path],
                             capture_output=True, text=True, timeout=30)
        return float(out.stdout.strip() or 0)
    except Exception:
        return 0.0


def pick_file_native() -> str | None:
    """Open the system file dialog in a child process (tkinter)."""
    code = (
        "import tkinter as tk; from tkinter import filedialog;"
        "r=tk.Tk(); r.withdraw(); r.attributes('-topmost', True);"
        "p=filedialog.askopenfilename(title='Choose a video', filetypes=[('Video or audio',"
        "'*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.wmv *.flv *.mp3 *.wav *.m4a *.aac *.flac *.ogg *.opus'),"
        "('All files','*.*')]); print(p or '')"
    )
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                             text=True, timeout=600)
    except Exception:
        return None
    if out.returncode != 0:
        raise RuntimeError("no-dialog")
    path = out.stdout.strip()
    return path or None


def safe_name(name: str) -> str:
    base = os.path.basename(name).strip() or "video.mp4"
    keep = "".join(c for c in base if c.isalnum() or c in " ._-()")
    return keep[:120] or "video.mp4"


def open_folder(path: str) -> None:
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if sys.platform.startswith("win"):
        if os.path.isfile(path):
            subprocess.Popen(["explorer", "/select,", path])
        else:
            os.startfile(folder)  # noqa: S606 — local folder the app wrote to
    elif sys.platform == "darwin":
        subprocess.Popen(["open", folder])
    else:
        subprocess.Popen(["xdg-open", folder])


# ── job runner ─────────────────────────────────────────────────────────────

def start_job(path: str, spoken: str, subtitles: str, engine: str) -> None:
    if subtitles == "same":
        task, target = "transcribe", ""
    else:
        task, target = "translate", subtitles
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["VSCL_AISUBS_TARGET_LANG"] = target
    if engine == "online":
        env["VSCL_AISUBS_BACKEND"] = "groq"
        env["VSCL_AISUBS_TRANSLATOR"] = "groq"
    else:
        env["VSCL_AISUBS_BACKEND"] = "auto"
        env["VSCL_AISUBS_TRANSLATOR"] = "offline"
    cmd = [sys.executable, "-u", CLI, path, "recommended", spoken or "auto", task]
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform.startswith("win") else 0
    proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, creationflags=flags,
                            start_new_session=not sys.platform.startswith("win"))
    with JOB_LOCK:
        JOB.clear()
        JOB.update({"state": "running", "file": path, "message": "Starting...",
                    "cues": 0, "last": "", "progress": 0.0, "duration": 0.0,
                    "srt": None, "error": None, "proc": proc, "started": time.time()})
    threading.Thread(target=_watch, args=(proc, path), daemon=True).start()
    threading.Thread(target=_set_duration, args=(path,), daemon=True).start()
    threading.Thread(target=lambda: proc.stderr.read(), daemon=True).start()


def _set_duration(path: str) -> None:
    d = media_duration(path)
    with JOB_LOCK:
        JOB["duration"] = d


def _watch(proc, path: str) -> None:
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        with JOB_LOCK:
            if JOB.get("proc") is not proc:
                return
            kind = ev.get("type")
            if kind == "status":
                JOB["message"] = ev.get("msg", "")
                JOB.setdefault("log", []).append(JOB["message"])
            elif kind == "sub":
                JOB["cues"] = ev.get("i", JOB["cues"])
                JOB["last"] = ev.get("text", "")
                if JOB.get("duration"):
                    JOB["progress"] = min(0.99, float(ev.get("end", 0)) / JOB["duration"])
            elif kind == "error":
                JOB["error"] = ev.get("msg", "Something went wrong.")
            elif kind == "done":
                JOB["srt"] = ev.get("srt_path")
                JOB["cues"] = ev.get("segments", JOB["cues"])
    proc.wait()
    with JOB_LOCK:
        if JOB.get("proc") is not proc or JOB["state"] == "cancelled":
            return
        if JOB.get("srt"):
            JOB["state"], JOB["progress"] = "done", 1.0
        elif JOB.get("error"):
            JOB["state"] = "error"
            JOB["error"] = friendly_error(JOB["error"], *JOB.get("log", []))
        elif proc.returncode == 0:
            JOB["state"], JOB["error"] = "error", "No speech was found in this file."
        else:
            JOB["state"] = "error"
            JOB["error"] = JOB.get("error") or "The subtitle engine stopped unexpectedly."


FRIENDLY = (
    ("401", "Groq did not accept your key. Press \u201cChange key\u201d, paste it again, and retry."),
    ("Cannot reach Groq", "I can't reach Groq. Check your internet connection and try again."),
    ("rate limit", "Groq's free limit is used up for now. Wait a few minutes and try again."),
    ("HTTP 429", "Groq's free limit is used up for now. Wait a few minutes and try again."),
    ("ffmpeg not found", "FFmpeg is missing. Open PowerShell, type  winget install ffmpeg  and restart the app."),
    ("No speech", "No speech was found in this file."),
    ("not available", "The private option is not set up on this computer. Use \u201cFast, online\u201d instead."),
)


def friendly_error(*texts: str) -> str:
    joined = " ".join(t for t in texts if t)
    for needle, msg in FRIENDLY:
        if needle.lower() in joined.lower():
            return msg
    return (texts[0] if texts and texts[0] else "Something went wrong.") 


def cancel_job() -> None:
    with JOB_LOCK:
        proc = JOB.get("proc")
        if not proc or JOB.get("state") != "running":
            return
        JOB["state"] = "cancelled"
        JOB["message"] = "Stopped."
    try:
        if sys.platform.startswith("win"):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        proc.kill()


def job_view() -> dict:
    with JOB_LOCK:
        view = {k: v for k, v in JOB.items() if k not in ("proc", "log")}
    if view.get("srt"):
        view["srt_name"] = os.path.basename(view["srt"])
    if view.get("file"):
        view["file_name"] = os.path.basename(view["file"])
    if view.get("started"):
        view["elapsed"] = int(time.time() - view["started"])
    return view


# ── HTTP ───────────────────────────────────────────────────────────────────

TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml"}


class Handler(BaseHTTPRequestHandler):
    server_version = "AISubtitles"

    def log_message(self, *args):  # quiet console
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False
        origin = self.headers.get("Origin")
        if self.command != "GET" and origin:
            return urlparse(origin).hostname in ("127.0.0.1", "localhost")
        return True

    def _json(self, data, code=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 100_000:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        if not self._host_ok():
            return self._json({"error": "forbidden"}, 403)
        url = urlparse(self.path)
        if url.path == "/api/setup":
            return self._json({"groq_key": groq_key_set(),
                               "ffmpeg": bool(shutil.which("ffmpeg")),
                               "local": local_engine_ready()})
        if url.path == "/api/status":
            return self._json(job_view())
        if url.path == "/api/download":
            srt = job_view().get("srt")
            if not srt or not os.path.isfile(srt):
                return self._json({"error": "No subtitle file yet."}, 404)
            with open(srt, "rb") as f:
                data = f.read()
            name = os.path.basename(srt)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-subrip; charset=utf-8")
            self.send_header("Content-Disposition",
                             f"attachment; filename*=UTF-8''{quote(name)}")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        rel = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC, rel))
        if not full.startswith(STATIC) or not os.path.isfile(full):
            return self._json({"error": "not found"}, 404)
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", TYPES.get(os.path.splitext(full)[1], "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_PUT(self):
        if not self._host_ok():
            return self._json({"error": "forbidden"}, 403)
        url = urlparse(self.path)
        if url.path != "/api/upload":
            return self._json({"error": "not found"}, 404)
        name = safe_name(parse_qs(url.query).get("name", ["video.mp4"])[0])
        if not name.lower().endswith(VIDEO_EXT):
            return self._json({"error": "Please choose a video or audio file."}, 400)
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        stem, ext = os.path.splitext(name)
        dest = os.path.join(UPLOAD_DIR, name)
        n = 1
        while os.path.exists(dest):
            dest = os.path.join(UPLOAD_DIR, f"{stem} ({n}){ext}")
            n += 1
        left = int(self.headers.get("Content-Length") or 0)
        with open(dest, "wb") as f:
            while left > 0:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        return self._json({"path": dest, "name": os.path.basename(dest)})

    def do_POST(self):
        if not self._host_ok():
            return self._json({"error": "forbidden"}, 403)
        path = urlparse(self.path).path
        body = self._body()
        if path == "/api/pick":
            try:
                chosen = pick_file_native()
            except RuntimeError:
                return self._json({"fallback": True})
            if not chosen:
                return self._json({"cancelled": True})
            return self._json({"path": chosen, "name": os.path.basename(chosen)})
        if path == "/api/key":
            key = str(body.get("key", "")).strip()
            if not key or len(key) > 200 or any(c.isspace() for c in key):
                return self._json({"error": "That key does not look right."}, 400)
            with open(KEY_FILE, "w", encoding="utf-8") as f:
                f.write(key + "\n")
            return self._json({"ok": True})
        if path == "/api/run":
            if job_view().get("state") == "running":
                return self._json({"error": "Already making subtitles. Wait or stop it."}, 409)
            media = str(body.get("path", ""))
            if not os.path.isfile(media):
                return self._json({"error": "I can't find that file. Choose it again."}, 400)
            spoken = str(body.get("spoken", "auto"))
            subs = str(body.get("subtitles", "same"))
            engine = "online" if body.get("engine") == "online" else "private"
            for code in (spoken, subs):
                if not (code.replace("-", "").isalnum() and len(code) <= 10):
                    return self._json({"error": "Unknown language."}, 400)
            if engine == "online" and not groq_key_set():
                return self._json({"error": "Add your free Groq key first."}, 400)
            start_job(media, spoken, subs, engine)
            return self._json({"ok": True})
        if path == "/api/cancel":
            cancel_job()
            return self._json({"ok": True})
        if path == "/api/open-folder":
            target = job_view().get("srt") or job_view().get("file")
            if target:
                open_folder(target)
            return self._json({"ok": True})
        return self._json({"error": "not found"}, 404)


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}/"
    print(f"AI Subtitles is running at {url}")
    print("Keep this window open while you use it. Close it to stop.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        cancel_job()


if __name__ == "__main__":
    main()
