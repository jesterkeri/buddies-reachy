#!/bin/sh
# Full-stack DEV/TEST supervisor: storage sidecar -> reachy sim daemon (headless)
# -> sim bridge (software-GL osmesa) -> Python backend -> Caddy (serves the built
# frontend + proxies the API). Software GL renders the sim without a GPU/display.
set -eu

export HOME="${HOME:-/data}"
export BUDDIES_HOME="${BUDDIES_HOME:-/data/.buddies}"
export STORAGE_ROOT="${STORAGE_ROOT:-/data/.buddies/storage}"
export STORAGE_BACKEND="${STORAGE_BACKEND:-local}"
export BUDDIES_BIND_HOST="${BUDDIES_BIND_HOST:-127.0.0.1}"
export SIDECAR_PORT="${SIDECAR_PORT:-3007}"
export BUDDIES_SIDECAR_URL="${BUDDIES_SIDECAR_URL:-http://127.0.0.1:${SIDECAR_PORT}}"
export MUJOCO_GL="${MUJOCO_GL:-osmesa}"
export PORT="${PORT:-8080}"

mkdir -p "$BUDDIES_HOME" "$STORAGE_ROOT"
echo "[devstack] HOME=$HOME PORT=$PORT MUJOCO_GL=$MUJOCO_GL"

PIDS=""
term() { echo "[devstack] shutting down (signal)"; [ -n "$PIDS" ] && kill $PIDS 2>/dev/null || true; exit 143; }
trap term INT TERM

# 1) storage sidecar (:3007) — wait for it to claim the lock + bind.
echo "[devstack] sidecar..."
( cd /app/sidecar && node server.mjs ) &
SIDECAR_PID=$!
healthy=0
i=0
while [ "$i" -lt 30 ]; do
  if node -e "fetch('http://127.0.0.1:'+(process.env.SIDECAR_PORT||3007)+'/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))" 2>/dev/null; then
    echo "[devstack] sidecar healthy"; healthy=1; break
  fi
  kill -0 "$SIDECAR_PID" 2>/dev/null || { echo "[devstack] sidecar died during startup"; exit 1; }
  i=$((i + 1)); sleep 1
done
# Codex MINOR: the sidecar is a core process — if it's alive but never healthy,
# abort instead of starting the rest of the stack against a dead store.
if [ "$healthy" -ne 1 ]; then
  echo "[devstack] sidecar never became healthy after 30s — aborting"
  kill "$SIDECAR_PID" 2>/dev/null || true
  exit 1
fi

# 2) reachy sim daemon, HEADLESS (:8000) — auxiliary (the sim view is optional).
echo "[devstack] reachy daemon (headless sim)..."
( cd /app && reachy-mini-daemon --sim --no-media --headless ) &
DAEMON_PID=$!

# 3) sim bridge (:6080) bound to 0.0.0.0 so the published port is reachable from
#    the host; MUJOCO_GL=osmesa makes mujoco.Renderer use software GL.
echo "[devstack] sim bridge (osmesa)..."
( cd /app && python reachy/sim_bridge.py --host 0.0.0.0 ) &
BRIDGE_PID=$!

# 4) Python backend: core :3000 + config :3001, loopback only.
echo "[devstack] backend..."
( cd /app && python backend/api.py ) &
BACKEND_PID=$!

# 5) Caddy on $PORT — serves the built frontend + proxies /api and config routes.
echo "[devstack] caddy on :$PORT..."
caddy run --config /app/docker/Caddyfile.devstack --adapter caddyfile &
CADDY_PID=$!

PIDS="$SIDECAR_PID $DAEMON_PID $BRIDGE_PID $BACKEND_PID $CADDY_PID"

# Core set = sidecar/backend/caddy. The daemon + bridge are auxiliary: if they
# wobble (e.g. a GL hiccup) the app core stays up so the container is inspectable.
while kill -0 "$SIDECAR_PID" 2>/dev/null \
   && kill -0 "$BACKEND_PID" 2>/dev/null \
   && kill -0 "$CADDY_PID"   2>/dev/null; do
  sleep 2
done

echo "[devstack] a core process exited — tearing down container"
kill $PIDS 2>/dev/null || true
exit 1
