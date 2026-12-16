#!/bin/bash
# Starts the site with Bridgebot on this Mac: http://localhost:3000
# Press Ctrl+C to stop everything this script started.
# Shows the internal pages (Data Analysis, Bridgebot). To see the site as the
# public does: INTERNAL_PAGES=0 ./start_local.sh
cd "$(dirname "$0")" || exit 1
export INTERNAL_PAGES="${INTERNAL_PAGES-1}" FLASK_HOST=127.0.0.1
pids=()
trap 'kill "${pids[@]}" 2>/dev/null' EXIT
trap 'exit 130' INT TERM

if ! curl -s -m 2 http://127.0.0.1:11434/api/tags >/dev/null; then
  ollama serve >/dev/null 2>&1 &
  pids+=($!)
fi
(cd thesis_rag && HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 exec .venv/bin/python bridgebot_server.py) &
pids+=($!)
.venv/bin/python backend/app.py &
pids+=($!)
BROWSER=none node node_modules/react-scripts/bin/react-scripts.js start
