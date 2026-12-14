#!/usr/bin/env bash
# Harbor verifier, run in its own container after the agent's is torn down. Harbor re-materializes
# the declared artifacts at their original paths, so the world's final snapshot is at
# /logs/world/final_snapshot.tar.gz; the checks and the seed drive arrived with this directory.
set -uo pipefail
mkdir -p /logs/verifier
# Harbor passes every provider variable, set or not; an empty one would read as "use this URL/key".
for var in ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL OPENAI_API_KEY OPENAI_BASE_URL GEMINI_API_KEY GOOGLE_API_KEY \
           FIREWORKS_API_KEY FIREWORKS_AI_API_KEY VERCEL_AI_GATEWAY_API_KEY LITELLM_PROXY_API_KEY \
           LITELLM_PROXY_API_BASE OLLAMA_API_BASE VERTEXAI_PROJECT VERTEXAI_LOCATION VERTEXAI_CREDENTIALS \
           DEEPSEEK_API_KEY MISTRAL_API_KEY GROQ_API_KEY TOGETHERAI_API_KEY \
           OPENROUTER_API_KEY XAI_API_KEY AZURE_API_KEY AZURE_API_BASE \
           AZURE_API_VERSION AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN \
           AWS_REGION_NAME; do
  [ -n "${!var:-}" ] || unset "$var"
done
SNAP=/logs/world/final_snapshot.tar.gz
GRADE_DIR=/tests
GRADER_PYTHON=/app/.venv/bin/python
copy_artifacts() {
  local name
  mkdir -p /logs/artifacts || return
  for name in error.txt grade.json grade.incomplete.json grade_details.json grade.log reward-details.json reward.json reward.void.json; do
    if [ -f "/logs/verifier/$name" ] && [ ! -e "/logs/artifacts/$name" ]; then
      cp -f "/logs/verifier/$name" /logs/artifacts/ || return
    fi
  done
  if [ -f /logs/agent/trajectory.json ] && [ ! -e /logs/artifacts/trajectory.json ]; then
    cp -f /logs/agent/trajectory.json /logs/artifacts/ || return
  fi
}
fail() {
  # Harbor scores reward.json and ignores the exit code: a grading crash leaves no reward, so Harbor
  # records the trial as RewardFileNotFoundError (its mean counts it as 0) and it can be run again.
  local exit_code="${2:-1}"
  # A grader that died part way may have written some of its outputs. None of them is a grade.
  rm -f /logs/verifier/reward.json /logs/verifier/grade.json /logs/verifier/grade_details.json \
        /logs/verifier/reward-details.json
  echo "$1" | tee /logs/verifier/error.txt
  printf '{"grading_error": true, "detail": %s}\n' "$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$1")" > /logs/verifier/grading_error.json
  copy_artifacts || true
  exit "$exit_code"
}
[ -s "$SNAP" ] || fail "no final snapshot at $SNAP (the world writes it when the agent signs off, or on world shutdown)"
[ -f "$GRADE_DIR/checks.json" ] && [ -d "$GRADE_DIR/seed/files" ] || fail "no /tests/{checks.json,seed/files}; re-export the package"
ls -l "$SNAP"
# The venv's interpreter is called by path, not through `uv run`: that would put /app/.venv/bin first on
# PATH, the judge inherits PATH, and its shell `python3` would then lack the document libraries
# (openpyxl, pandas, python-docx, pypdf) installed into the system Python for it.
cd / && "$GRADER_PYTHON" /opt/coworker-bench/grade_to_reward.py \
  --contract "$GRADE_DIR/checks.json" --seed-filesystem "$GRADE_DIR/seed/files" --snapshot "$SNAP" 2>&1 | tee /logs/verifier/grade.log
rc=${PIPESTATUS[0]}
if [ "$rc" -eq 4 ]; then
  # The grade finished INCOMPLETE. It is no grade, so fail removes grade.json, but it says
  # which check the judge could not finish: keep it under a name nothing scores.
  [ -f /logs/verifier/grade.json ] && cp -f /logs/verifier/grade.json /logs/verifier/grade.incomplete.json
  fail "the judge could not finish, a fault in grading: no reward (see grade.incomplete.json)" "$rc"
fi
[ "$rc" -eq 0 ] || fail "grader exited $rc (see grade.log)" "$rc"
[ -f /logs/verifier/reward.json ] || fail "grader exited 0 without writing reward.json"
# A VOID grade is withdrawn from reward.json: a reward of 0 would be scored as the agent's loss, when
# the world, not the agent, failed. Ungraded, the trial is RewardFileNotFoundError to Harbor and a
# verifier fault an evaluation platform can retry, then leave out of every score. The grade itself is kept.
if [ "$(python3 -c 'import json,sys; print(int(json.load(open(sys.argv[1])).get("void") == 1))' /logs/verifier/reward.json)" = 1 ]; then
  reasons=$(python3 -c 'import json,sys; h=(json.load(open(sys.argv[1])).get("runHealth") or {}); print("; ".join(h.get("reasons") or []))' /logs/verifier/grade.json 2>/dev/null)
  mv -f /logs/verifier/reward.json /logs/verifier/reward.void.json
  echo "VOID: ${reasons:-the world did not run as the task wrote it} (see grade.json runHealth)" | tee /logs/verifier/error.txt
  printf '{"grading_error": true, "void": true, "detail": %s}\n' "$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$(cat /logs/verifier/error.txt)")" > /logs/verifier/grading_error.json
  copy_artifacts || true
  exit 5
fi
copy_artifacts || echo "warning: could not copy verifier artifacts to /logs/artifacts" >&2
