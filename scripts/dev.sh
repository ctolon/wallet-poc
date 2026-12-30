#!/bin/sh
# `make dev`: the wallet server, the API with its worker, and the web application, without Docker. Ctrl-C stops all of them.
set -eu
cd "$(dirname "$0")/.."
[ -d web/node_modules ] || (cd web && npm ci --no-audit --no-fund)
uv sync -q --all-extras
(cd wallet-mcp && uv sync -q)
trap 'trap - INT TERM EXIT; kill 0' INT TERM EXIT
(cd wallet-mcp && exec uv run -q server.py) &
until curl -sf http://127.0.0.1:8100/health > /dev/null; do sleep 0.3; done
(cd web && API_URL="http://127.0.0.1:${API_PORT:-8000}" API_KEY_FILE=../deploy/secrets/web_api_key SESSION_SECRET_FILE=../deploy/secrets/web_session_secret exec npm run dev) &
uv run --all-extras python -m wallet_assistant.dev --data "${DATA:-data/dev}" --sqlite "$@"
