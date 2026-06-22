#!/bin/sh
# #93 single-container supervisor: Node sidecar -> Python backend -> Caddy (fg).
# If ANY of the three critical processes dies, the container exits so Railway
# restarts it. POSIX sh (Bookworm's /bin/sh is dash, which supports `wait -n`;
# a poll-loop fallback is included for stricter shells).
set -eu

# --- Persistence: point BOTH the backend (BUDDIES_HOME: auth.db, memory,
# pending, tech_profile, key cache) AND the sidecar (STORAGE_ROOT: blob store)
# at the mounted Railway volume so they survive redeploys/restarts. ---
export HOME="${HOME:-/data}"
export BUDDIES_HOME="${BUDDIES_HOME:-/data/.buddies}"
export STORAGE_ROOT="${STORAGE_ROOT:-/data/.buddies/storage}"
export STORAGE_BACKEND="${STORAGE_BACKEND:-local}"

# --- Loopback ports (backend MUST bind loopback or auth.py SystemExits). ---
export BUDDIES_BIND_HOST="${BUDDIES_BIND_HOST:-127.0.0.1}"
export BUDDIES_CORE_PORT="${BUDDIES_CORE_PORT:-3000}"
export BUDDIES_CONFIG_PORT="${BUDDIES_CONFIG_PORT:-3001}"
export SIDECAR_PORT="${SIDECAR_PORT:-3007}"
export BUDDIES_SIDECAR_URL="${BUDDIES_SIDECAR_URL:-http://127.0.0.1:${SIDECAR_PORT}}"

mkdir -p "$BUDDIES_HOME" "$STORAGE_ROOT"

# Caddy needs $PORT; Railway injects it. Default for a local `docker run`.
export PORT="${PORT:-8080}"

echo "[start] HOME=$HOME BUDDIES_HOME=$BUDDIES_HOME STORAGE_ROOT=$STORAGE_ROOT PORT=$PORT"

PIDS=""
term() {
	echo "[start] shutting down (signal)"
	# shellcheck disable=SC2086
	[ -n "$PIDS" ] && kill $PIDS 2>/dev/null || true
	exit 143
}
trap term INT TERM

# 1) Node storage sidecar on 127.0.0.1:3007 (claims the STORAGE_ROOT lock).
echo "[start] launching sidecar..."
( cd /app/sidecar && node server.mjs ) &
SIDECAR_PID=$!
PIDS="$SIDECAR_PID"

# Wait for the sidecar to claim its lock + bind before the backend dials it.
i=0
while [ "$i" -lt 30 ]; do
	if node -e "fetch('http://127.0.0.1:'+(process.env.SIDECAR_PORT||3007)+'/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))" 2>/dev/null; then
		echo "[start] sidecar healthy"
		break
	fi
	if ! kill -0 "$SIDECAR_PID" 2>/dev/null; then
		echo "[start] sidecar exited during startup — aborting"
		exit 1
	fi
	i=$((i + 1))
	sleep 1
done

# 2) Python backend: core :3000 + config :3001, loopback-only.
echo "[start] launching backend..."
( cd /app && python backend/api.py ) &
BACKEND_PID=$!
PIDS="$SIDECAR_PID $BACKEND_PID"

# 3) Caddy on $PORT (backgrounded so the supervisor can watch all three).
echo "[start] launching caddy on :$PORT..."
caddy run --config /app/Caddyfile --adapter caddyfile &
CADDY_PID=$!
PIDS="$SIDECAR_PID $BACKEND_PID $CADDY_PID"

# Block until the FIRST of the three exits, then bring the container down.
if wait -n 2>/dev/null; then :; else
	while kill -0 "$SIDECAR_PID" 2>/dev/null \
	   && kill -0 "$BACKEND_PID" 2>/dev/null \
	   && kill -0 "$CADDY_PID"   2>/dev/null; do
		sleep 2
	done
fi

echo "[start] a critical process exited — tearing down container"
# shellcheck disable=SC2086
kill $PIDS 2>/dev/null || true
exit 1
