#!/usr/bin/env bash
# Entrypoint of the `world` service in a Harbor package. Starts the gateway and writes the final
# snapshot when the coordinator records sign-off or the container stops.
set -euo pipefail
WORLD_LOGS="${CB_WORLD_LOGS:-/app/world-logs}"
export CB_WORLD_LOGS="$WORLD_LOGS"
# Packages that mount the compiled task elsewhere name it with CB_HARBOR_BUILD_DIR.
export CB_WORLD_DIR="${CB_WORLD_DIR:-${CB_HARBOR_BUILD_DIR:-/app/world}}"
export PORT=8080
mkdir -p "$WORLD_LOGS"
# The agent's container reads this volume: the log folder and boot.log hold nothing of the task, and
# the final snapshot is root-only (boot.py).
chmod 755 "$WORLD_LOGS"
# Harbor keeps this volume when it retries a trial, so start each attempt with a fresh log.
: > "$WORLD_LOGS/boot.log"
chmod 644 "$WORLD_LOGS/boot.log"
# Harbor passes every provider variable, set or not; an empty one would read as "use this URL/key".
for var in ANTHROPIC_API_KEY ANTHROPIC_BASE_URL OPENAI_API_KEY OPENAI_BASE_URL GEMINI_API_KEY GOOGLE_API_KEY \
           FIREWORKS_API_KEY FIREWORKS_AI_API_KEY VERCEL_AI_GATEWAY_API_KEY LITELLM_PROXY_API_KEY \
           LITELLM_PROXY_API_BASE OLLAMA_API_BASE VERTEXAI_PROJECT VERTEXAI_LOCATION VERTEXAI_CREDENTIALS \
           DEEPSEEK_API_KEY MISTRAL_API_KEY GROQ_API_KEY TOGETHERAI_API_KEY \
           OPENROUTER_API_KEY XAI_API_KEY AZURE_API_KEY AZURE_API_BASE \
           AZURE_API_VERSION AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN \
           AWS_REGION_NAME; do
  [ -n "${!var:-}" ] || unset "$var"
done
probe_error=$(timeout -k 1s 25s uv run --project /app/runtimes/agent python /opt/coworker-bench/world_model_probe.py 2>/dev/null) || {
  printf '%s\n' "${probe_error:-[world] Coworker model probe could not start or timed out; check CB_VCA_MODEL and its provider key}" |
    tee -a "$WORLD_LOGS/boot.log" >&2
  exit 1
}
# The gateway log holds coworker briefs and every actor's tool results, so it stays off the shared
# volume and is root-only (0600 before anything is written, and again if left over from an earlier start).
GATEWAY_LOG="${CB_GATEWAY_LOG:-/app/gateway.log}"
( umask 077 && : >> "$GATEWAY_LOG" )
chmod 600 "$GATEWAY_LOG"
( cd /app && exec uv run --project /app/runtimes/environment uvicorn coworker_bench.environment.server:app --host 0.0.0.0 --port 8080 --timeout-keep-alive 75 ) \
  >> "$GATEWAY_LOG" 2>&1 &
GATEWAY_PID=$!
echo "[world] gateway pid $GATEWAY_PID booting $CB_WORLD_DIR" >> "$WORLD_LOGS/boot.log"
# /data/finalize is the only writer of the final snapshot (serialized, write-once). Three triggers
# call it: the watcher after sign_off, Harbor's collect hook, and the TERM/INT/EXIT cleanup.
SIGNED_OFF="/.apps_data/.coordinator/agent_meta/target_agent/signed_off.json"
FINAL="$WORLD_LOGS/final_snapshot.tar.gz"
# One finalize returns within 1095 s (FINALIZE_SECONDS in lifecycle.py); the request allows 15 s
# more, so a hung world cannot hold this script forever.
FINALIZE_MAX_SECONDS=1110
finalize() {
  if [ ! -s "$FINAL" ]; then
    curl -sf --max-time "$FINALIZE_MAX_SECONDS" -X POST http://127.0.0.1:8080/data/finalize \
      >> "$WORLD_LOGS/boot.log" 2>&1 || true
    echo >> "$WORLD_LOGS/boot.log"
  fi
}
cleanup() {
  trap - TERM INT EXIT
  finalize
  if kill -0 "$GATEWAY_PID" 2>/dev/null; then
    kill "$GATEWAY_PID" 2>/dev/null || true
    wait "$GATEWAY_PID" 2>/dev/null || true
  fi
}
trap cleanup TERM INT EXIT
# A failed finalize leaves no snapshot. The watcher retries with a growing pause, so an archive that
# always fails (a full disk) is not re-run every second.
WATCH_TRIES=5
(
  tries=0
  pause=1
  while kill -0 "$GATEWAY_PID" 2>/dev/null; do
    if [ -f "$SIGNED_OFF" ] && [ ! -f "$FINAL" ] && [ "$tries" -lt "$WATCH_TRIES" ]; then
      finalize
      tries=$((tries + 1))
      if [ ! -f "$FINAL" ]; then
        echo "[world] finalize after sign-off wrote no snapshot (try $tries of $WATCH_TRIES)" >> "$WORLD_LOGS/boot.log"
        sleep "$pause"
        pause=$((pause * 2))
      fi
    fi
    sleep 1
  done
) &
wait "$GATEWAY_PID"
