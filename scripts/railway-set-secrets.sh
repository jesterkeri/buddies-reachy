#!/usr/bin/env bash
# #93 — set the Railway SECRET env for the buddies demo backend WITHOUT printing
# any secret value. Run from the buddies-reachy repo root, after the project is
# linked (railway init/link -> project buddies-reachy-demo, service buddies-backend).
#
#   bash scripts/railway-set-secrets.sh
#
# Sets, with values never echoed (only key names + a count are printed):
#   - BUDDIES_AUTH_SECRET : a FRESH 32-byte hex secret, generated here. A new
#     instance wants its own secret; the demo encryption key derives from it.
#   - every OG_* line in backend/.env : your funded 0G provider creds, copied
#     verbatim so config.py reads them by the same names it does locally.
#
# The non-secret vars (BUDDIES_DEMO, BIND_HOST, chain allowlist, cookie-secure,
# storage backend) are already set; BUDDIES_PUBLIC_ORIGIN is set later (Vercel URL).
set -euo pipefail

ENV_FILE="backend/.env"

# Link THIS shell/dir to the project. The link is per-shell and may not carry
# over from another session, so do it here every run. These IDs only identify
# the project (buddies-reachy-demo / production / buddies-backend) — they are
# NOT secret; your railway auth is still required to use them. (No -w workspace
# flag: it broke the non-interactive link; the project ID is unique on its own.)
railway link -p caf35143-f8ba-4348-8105-3e0ecb3041ff -e 7af6ae94-fcaa-40be-855b-ada0d9dcb6f9 -s d6d5e0e8-c3f2-4986-bd95-3aad23ccbfc8

echo
echo "Railway target:"
railway status 2>/dev/null | sed -n '1,4p' || { echo "Not linked — run 'railway link' manually."; exit 1; }
echo

# 1) Fresh auth secret (generated locally, never printed).
if command -v openssl >/dev/null 2>&1; then
  SECRET="$(openssl rand -hex 32)"
elif command -v python >/dev/null 2>&1; then
  SECRET="$(python -c 'import secrets;print(secrets.token_hex(32))')"
else
  SECRET="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
fi
railway variables --skip-deploys --set "BUDDIES_AUTH_SECRET=$SECRET" >/dev/null 2>&1
unset SECRET
echo "set BUDDIES_AUTH_SECRET   (fresh, 32 bytes)"

# 2) 0G provider creds from backend/.env (every OG_* line).
[ -f "$ENV_FILE" ] || { echo "ERROR: $ENV_FILE not found — run from the repo root."; exit 1; }
count=0
while IFS= read -r line || [ -n "$line" ]; do
  line="${line%$'\r'}"          # strip a trailing CR (Windows CRLF .env)
  case "$line" in
    OG_*=*) ;;          # only OG_ assignments; skips comments + blanks
    *) continue ;;
  esac
  key="${line%%=*}"
  val="${line#*=}"
  # strip one layer of surrounding quotes if the dotenv value is quoted
  val="${val%\"}"; val="${val#\"}"
  val="${val%\'}"; val="${val#\'}"
  railway variables --skip-deploys --set "${key}=${val}" >/dev/null 2>&1
  unset val
  count=$((count + 1))
  echo "set ${key}"
done < "$ENV_FILE"

echo
echo "Done: BUDDIES_AUTH_SECRET + ${count} OG_* vars set on Railway (values not printed)."
[ "$count" -gt 0 ] || echo "WARNING: 0 OG_* vars found in $ENV_FILE — check the file."
echo "Next: tell Claude 'done' and it will run 'railway up' to deploy."
