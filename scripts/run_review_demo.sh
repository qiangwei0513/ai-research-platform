#!/usr/bin/env bash
# Local-only reviewer stack using the development and holdout frozen document sets.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
profile="${1:-v3}"
case "$profile" in v2|v3|v4|v4.1) ;; *) echo "用法: bash scripts/run_review_demo.sh [v2|v3|v4|v4.1]"; exit 2 ;; esac
export RESEARCH_FLOW_PROFILE="$profile"
: "${RESEARCH_MODEL:=qwen3:4b-instruct-2507-q4_K_M}"
: "${OPENAI_BASE_URL:=http://127.0.0.1:11434/v1}"
: "${OPENAI_API_KEY:=ollama}"
export RESEARCH_MODEL OPENAI_BASE_URL OPENAI_API_KEY
export OPENAI_AGENTS_DISABLE_TRACING=1 MODEL_MAX_OUTPUT_TOKENS="${MODEL_MAX_OUTPUT_TOKENS:-1536}"
export MYSQL_DSN='research:dev-research-password@tcp(127.0.0.1:13306)/research?charset=utf8mb4'
export REDIS_URL=redis://127.0.0.1:16379/0 QUEUE_REDIS_URL=redis://127.0.0.1:16380/0
export CACHE_PREFIX=q14_reviewer QUEUE_PREFIX=q14_reviewer
export GO_ADDR=127.0.0.1:18088 AGENT_SERVICE_URL=http://127.0.0.1:18080/research
export JWT_SECRET="${JWT_SECRET:-$(openssl rand -hex 32)}" FRONTEND_DIR="$ROOT/frontend"
for program in docker uv go openssl curl; do command -v "$program" >/dev/null || { echo "缺少 $program"; exit 1; }; done
docker compose -p q14-review-local up -d --wait
(cd agent-service && uv sync --locked)
runtime="$(mktemp -d)"
pids=()
cleanup() {
  for pid in "${pids[@]-}"; do [[ -n "$pid" ]] && kill "$pid" 2>/dev/null || true; done
  wait || true
  rm -rf "$runtime"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
(cd backend && go build -o "$runtime/api" . && go build -o "$runtime/worker" ./cmd/worker)
# Fail clearly if a different service is using a fixed local review port.
python3 - <<'PY'
import socket
for port in (18088,18080,8765):
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        s.bind(("127.0.0.1", port))
PY
bash scripts/serve_research_profile.sh "$profile" demo --host 127.0.0.1 --port 18080 & pids+=("$!")
python3 scripts/view_sources.py & pids+=("$!")
"$runtime/api" & pids+=("$!")
for i in {1..60}; do
  if curl -fsS http://127.0.0.1:18088/health >/dev/null 2>&1; then break; fi
  sleep 1
done
curl -fsS http://127.0.0.1:18088/health >/dev/null
"$runtime/worker" & pids+=("$!")
echo '打开 http://127.0.0.1:18088 ，注册或登录，并从 http://127.0.0.1:8765/ 复制一道原题。'
echo 'Ctrl+C 停止应用和资料索引。可另行运行 docker compose -p q14-review-local stop 停止数据库与 Redis。'
while :; do
  for pid in "${pids[@]}"; do kill -0 "$pid" 2>/dev/null || { echo '一个演示服务已退出，请检查上方日志。'; exit 1; }; done
  sleep 2
done
