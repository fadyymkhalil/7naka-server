# 7naka Tube — download server

Server-side download for the 7naka Tube app. The app's on-device yt-dlp
gets caught and blocked by YouTube / TikTok / Facebook; this service
downloads on a server instead — the same trick Telegram download bots
and Snaptube use.

## Run locally

```bash
NAKA_TOKEN=my-secret ./run.sh
# or: python3 server.py   (needs yt-dlp + ffmpeg installed)
```

## API

All of `/download`, `/status`, `/file` need the token:
header `X-Auth-Token: <token>` (or `?token=<token>` on GET).
`/health` needs no token.

| Route | What it does |
|---|---|
| `GET /health` | `{"ok": true, "ytdlp": "2026.11.23", ...}` |
| `POST /download` `{"url": "...", "format": "best"\|"720"\|"1080"\|"480"\|"360"\|"mp3"}` | queues a job → `{"job_id", "status": "queued"}` |
| `GET /status/<job_id>` | `{"status": "queued"\|"downloading"\|"done"\|"failed", "progress": 0-100, "title", "error"}` |
| `GET /file/<job_id>` | the finished file (download) |

One job at a time (free-tier RAM is ~512 MB). Finished files are
deleted after `FILE_TTL_HOURS` (default 1 hour).

## Deploy (free, no credit card)

Render free tier — see `../SERVER_SETUP.md` for the full step-by-step.
Short version: push this folder to GitHub, in Render do
**New → Web Service → pick the repo → Docker → Free plan**,
set env var `NAKA_TOKEN` to a secret you invent, deploy, copy the
service URL (e.g. `https://sevenaka-tube-server.onrender.com`) into
the app's Settings → **Download server**.

## Env vars

| Var | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | listen port (Render sets this) |
| `NAKA_TOKEN` | random, printed in logs | secret token the app must send |
| `JOBS_DIR` | `./jobs` | where downloads go |
| `FILE_TTL_HOURS` | `1` | delete finished files after N hours |
