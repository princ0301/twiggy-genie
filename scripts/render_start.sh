#!/usr/bin/env bash

set -u

uv run --no-dev uvicorn main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8000}" &
api_pid=$!

uv run --no-dev python -m backend.worker \
  --poll-seconds "${WORKER_POLL_SECONDS:-5}" &
worker_pid=$!

cleanup() {
  kill "$api_pid" "$worker_pid" 2>/dev/null || true
}

trap cleanup INT TERM EXIT

wait -n "$api_pid" "$worker_pid"
exit $?
