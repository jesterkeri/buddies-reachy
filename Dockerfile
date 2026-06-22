# #93 single-origin backend container: Python FastAPI backend + Node storage
# sidecar, fronted by Caddy on Railway's $PORT. The FRONTEND is NOT in this
# image (it is hosted on Vercel, which proxies /api -> this container).
#
# Base: Node 20 (Bookworm) so npm is first-class; Python 3.11 + Caddy via apt.
# Bookworm's python3 is 3.11, which satisfies backend/requirements.txt (>=3.11).
FROM node:20-bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1

# System deps: Python 3.11 + venv/pip, and the Caddy official apt repo.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3 python3-venv python3-pip \
      ca-certificates curl gnupg debian-keyring debian-archive-keyring apt-transport-https \
 && curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
      | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg \
 && curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
      > /etc/apt/sources.list.d/caddy-stable.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends caddy \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python deps in an isolated venv on PATH (so `python` == the venv interpreter).
ENV VIRTUAL_ENV=/opt/venv PATH=/opt/venv/bin:$PATH
RUN python3 -m venv /opt/venv
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --upgrade pip && pip install -r /app/backend/requirements.txt

# Sidecar npm deps (production only). No package-lock in the repo today -> npm
# install; switch to `npm ci --omit=dev` once a sidecar/package-lock.json exists.
COPY sidecar/package.json /app/sidecar/package.json
RUN cd /app/sidecar && npm install --omit=dev

# App source + deploy artifacts.
COPY . /app
RUN chmod +x /app/start.sh

# Railway terminates TLS at its edge and injects $PORT; Caddy listens on it.
EXPOSE 8080

CMD ["/app/start.sh"]
