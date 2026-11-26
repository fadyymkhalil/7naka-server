#!/usr/bin/env python3
"""
7naka Tube — server-side download service (v1.0.0).

WHY THIS EXISTS (note 67, Fady's diagnosis, proven right):
on-device yt-dlp gets caught and blocked by YouTube / TikTok /
Facebook ("Sign in to confirm you're not a bot", 403 on fragments).
Telegram bots and Snaptube work because the download happens on a
SERVER, not on the phone. This service is that server side: the app
sends a link, the server downloads it with yt-dlp + ffmpeg and the
app fetches the finished file.

Runs anywhere Python 3.11+ exists. No web framework needed — pure
stdlib (http.server), so the only real dependencies are yt-dlp and
ffmpeg. One job at a time (a free-tier box has ~512 MB RAM; a
parallel 1080p merge would OOM it).

API
  GET  /health            -> {"ok": true, "ytdlp": "2026.11.23", ...}
  POST /download          {url, format} -> {"job_id", "status": "queued"}
  GET  /status/<job_id>   -> {"status", "progress", "title", "error"}
  GET  /file/<job_id>     -> the finished file (download)
  All of /download, /status, /file need the token:
  header  X-Auth-Token: <token>   (or ?token=<token> on GET).
  /health needs no token (Render's health check hits it).

Env
  PORT        listen port (Render sets this; default 8080)
  NAKA_TOKEN  secret token the app must send. If unset, a random
              token is generated at startup and printed in the log —
              copy it from the Render logs on first deploy, or better
              set NAKA_TOKEN in the Render dashboard.
  JOBS_DIR    where downloads go (default ./jobs)
  FILE_TTL_HOURS  delete finished files after N hours (default 1)

Deploy: see README.md / render.yaml / Dockerfile in this folder.
"""

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0"

PORT = int(os.environ.get("PORT", "8080"))
JOBS_DIR = os.environ.get("JOBS_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "jobs"))
FILE_TTL_HOURS = float(os.environ.get("FILE_TTL_HOURS", "1"))

TOKEN = os.environ.get("NAKA_TOKEN", "")
if not TOKEN:
    TOKEN = secrets.token_urlsafe(24)
    print("[7naka-server] NAKA_TOKEN not set — generated one-time token:", TOKEN, flush=True)
    print("[7naka-server] Set NAKA_TOKEN in your host dashboard and restart.", flush=True)

YTDLP = shutil.which("yt-dlp") or (sys.executable + " -m yt_dlp")
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

os.makedirs(JOBS_DIR, exist_ok=True)

# ---------------------------------------------------------------- jobs
# One job at a time: a free-tier box (512 MB) cannot merge two 1080p
# videos in parallel. Extra requests queue up and run in order.
jobs = {}          # job_id -> dict
jobs_lock = threading.Lock()
queue = []         # job_ids in order
queue_cond = threading.Condition()


def log(msg):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def new_job(url, fmt):
    job_id = secrets.token_hex(8)
    job = {
        "id": job_id, "url": url, "format": fmt,
        "status": "queued", "progress": 0,
        "title": "", "filename": "", "error": "",
        "created": time.time(), "file": None,
    }
    with jobs_lock:
        jobs[job_id] = job
    with queue_cond:
        queue.append(job_id)
        queue_cond.notify()
    return job


def set_job(job_id, **kw):
    with jobs_lock:
        job = jobs.get(job_id)
        if job:
            job.update(kw)


def get_job(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        return dict(job) if job else None


def format_args(fmt):
    """Map the app's format string to a yt-dlp -f selector."""
    if fmt == "mp3":
        return ["-f", "bestaudio", "--extract-audio", "--audio-format", "mp3"]
    if fmt and fmt.isdigit():
        h = int(fmt)
        return ["-f", f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best",
                "--merge-output-format", "mp4"]
    # "best" or anything else: best video up to 1080p + best audio.
    return ["-f", "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
            "--merge-output-format", "mp4"]


PROGRESS_RE = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")


def run_job(job_id):
    job = get_job(job_id)
    if not job:
        return
    set_job(job_id, status="downloading")
    job_dir = os.path.join(JOBS_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)
    out_tpl = os.path.join(job_dir, "%(title).80s-%(id)s.%(ext)s")
    cmd = YTDLP.split() + format_args(job["format"]) + [
        "--no-playlist", "--no-warnings",
        "--restrict-filenames",
        "--socket-timeout", "20",
        "--retries", "3", "--fragment-retries", "3",
        "--ffmpeg-location", FFMPEG,
        "-o", out_tpl,
        job["url"],
    ]
    log(f"job {job_id}: downloading {job['url']} format={job['format']}")
    title = ""
    last_lines = []
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            last_lines.append(line)
            del last_lines[:-8]
            m = PROGRESS_RE.search(line)
            if m:
                try:
                    set_job(job_id, progress=int(float(m.group(1))))
                except ValueError:
                    pass
            if "[Merger]" in line or "Merging" in line:
                set_job(job_id, progress=100)
            if line.startswith("[download] Destination:"):
                title = line.split("Destination:", 1)[1].strip()
        rc = proc.wait()
        files = sorted(
            (os.path.join(job_dir, f) for f in os.listdir(job_dir)
             if os.path.isfile(os.path.join(job_dir, f))),
            key=lambda p: os.path.getsize(p), reverse=True,
        )
        done = [f for f in files if os.path.getsize(f) > 0]
        if rc == 0 and done:
            final = done[0]
            set_job(job_id, status="done", progress=100,
                    title=os.path.basename(final), filename=os.path.basename(final),
                    file=final)
            log(f"job {job_id}: done -> {os.path.basename(final)} "
                f"({os.path.getsize(final)} bytes)")
        else:
            # Keep yt-dlp's own ERROR line so the app can show WHY it
            # failed (bot check, 403, unsupported URL...) instead of a
            # bare exit code.
            err_lines = [l for l in last_lines if "ERROR:" in l]
            err = (err_lines[-1].split("ERROR:", 1)[1].strip()
                   if err_lines else f"yt-dlp exited with code {rc}")
            set_job(job_id, status="failed", error=err[:500])
            log(f"job {job_id}: FAILED {err[:300]}")
            shutil.rmtree(job_dir, ignore_errors=True)
    except Exception as e:
        log(f"job {job_id}: FAILED {e}\n{traceback.format_exc()}")
        set_job(job_id, status="failed", error=str(e)[:500])
        shutil.rmtree(job_dir, ignore_errors=True)


def worker():
    while True:
        with queue_cond:
            while not queue:
                queue_cond.wait()
            job_id = queue.pop(0)
        run_job(job_id)


def cleanup_loop():
    """Delete finished job files older than FILE_TTL_HOURS."""
    ttl = FILE_TTL_HOURS * 3600
    while True:
        time.sleep(600)
        now = time.time()
        with jobs_lock:
            stale = [jid for jid, j in jobs.items()
                     if j.get("status") in ("done", "failed")
                     and now - j["created"] > ttl]
            for jid in stale:
                job = jobs.pop(jid, None)
                if job:
                    shutil.rmtree(os.path.join(JOBS_DIR, jid), ignore_errors=True)
                    log(f"cleanup: removed job {jid}")


# ---------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # -- helpers ------------------------------------------------------
    def send_json(self, code, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, code, text):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authed(self, query):
        hdr = self.headers.get("X-Auth-Token", "")
        q = query.get("token", [""])[0]
        return hdr == TOKEN or q == TOKEN

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return None

    def log_message(self, fmt, *args):  # keep Render logs clean
        pass

    # -- routes -------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/health"):
            ytdlp_v = ""
            try:
                ytdlp_v = subprocess.run(
                    YTDLP.split() + ["--version"],
                    capture_output=True, text=True, timeout=20,
                ).stdout.strip()
            except Exception:
                pass
            self.send_json(200, {
                "ok": True, "service": "7naka-tube-server",
                "version": VERSION, "ytdlp": ytdlp_v,
                "ffmpeg": bool(shutil.which("ffmpeg")),
            })
            return

        if not self.authed(query):
            self.send_json(401, {"ok": False, "error": "unauthorized"})
            return

        if path.startswith("/status/"):
            job = get_job(path[len("/status/"):].strip("/"))
            if not job:
                self.send_json(404, {"ok": False, "error": "job not found"})
                return
            self.send_json(200, {
                "ok": True, "job_id": job["id"], "status": job["status"],
                "progress": job["progress"], "title": job["title"],
                "filename": job["filename"], "error": job["error"],
            })
            return

        if path.startswith("/file/"):
            job = get_job(path[len("/file/"):].strip("/"))
            if not job or job["status"] != "done" or not job.get("file"):
                self.send_json(404, {"ok": False, "error": "file not ready"})
                return
            fpath = job["file"]
            if not os.path.isfile(fpath):
                self.send_json(404, {"ok": False, "error": "file gone"})
                return
            size = os.path.getsize(fpath)
            fname = job["filename"] or os.path.basename(fpath)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header(
                "Content-Disposition",
                'attachment; filename="%s"' % fname.replace('"', ""))
            self.end_headers()
            with open(fpath, "rb") as f:
                shutil.copyfileobj(f, self.wfile, length=256 * 1024)
            return

        self.send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/download":
            self.send_json(404, {"ok": False, "error": "not found"})
            return
        query = urllib.parse.parse_qs(parsed.query)
        if not self.authed(query):
            self.send_json(401, {"ok": False, "error": "unauthorized"})
            return
        body = self.read_json()
        if body is None:
            self.send_json(400, {"ok": False, "error": "bad json"})
            return
        url = (body.get("url") or "").strip()
        fmt = (body.get("format") or "best").strip()
        if not url or not (url.startswith("http://") or url.startswith("https://")):
            self.send_json(400, {"ok": False, "error": "missing or invalid url"})
            return
        job = new_job(url, fmt)
        log(f"job {job['id']}: queued {url} format={fmt}")
        self.send_json(200, {"ok": True, "job_id": job["id"], "status": "queued"})


def main():
    log(f"7naka-tube-server {VERSION} starting on port {PORT}")
    log(f"yt-dlp: {YTDLP} | ffmpeg: {FFMPEG} | jobs: {JOBS_DIR} "
        f"| file TTL: {FILE_TTL_HOURS}h")
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=cleanup_loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
