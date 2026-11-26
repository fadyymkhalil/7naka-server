# 7naka Tube download server — Render free tier (Docker)
FROM python:3.12-slim

WORKDIR /app

# ffmpeg (merge video+audio) + curl (health check). No other system deps.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg curl \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py .

# Render sets $PORT at runtime; the server reads it.
ENV JOBS_DIR=/tmp/jobs
EXPOSE 8080

CMD ["python3", "server.py"]
