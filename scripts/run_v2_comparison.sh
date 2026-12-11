#!/usr/bin/env bash
# Run all three systems locally against a chosen frozen suite, then prepare its blind packet.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
suite="${1:-holdout}"
out="${2:?用法: bash scripts/run_v2_comparison.sh holdout、dev 或 final 新输出目录}"
case "$suite" in
  holdout) data="$root/eval/holdout-v2"; repeats=1 ;;
  dev) data="$root/eval"; repeats=2 ;;
  final) data="$root/eval/holdout-v3"; repeats=1 ;;
  *) echo '第一个参数必须为 holdout、dev 或 final' >&2; exit 2 ;;
esac
[[ ! -e "$out" ]] || { echo '请另选一个新的输出目录。' >&2; exit 2; }
repo_old=18d9628fbde025ce3503c3994d054aca8fd54c90
repo_new=fc7f413abd296117c33d681126f1ccd54a6a0f41
git -C "$root" cat-file -e "$repo_old^{commit}"
git -C "$root" cat-file -e "$repo_new^{commit}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
# Isolate code, not the model or hardware: both processes use the same locked SDK.
revisions=("old:$repo_old" "new:$repo_new")
if [[ "$suite" = final ]]; then revisions+=("final:acf107e5655673578c3753fe97d454d19b46062b"); fi
for pair in "${revisions[@]}"; do
  name="${pair%%:*}"; rev="${pair#*:}"
  mkdir -p "$tmp/$name"
  git -C "$root" archive "$rev" -- agent-service | tar -x -C "$tmp/$name"
done
cmp "$tmp/old/agent-service/uv.lock" "$tmp/new/agent-service/uv.lock"
(cd "$tmp/new/agent-service" && uv sync --locked)
py="$tmp/new/agent-service/.venv/bin/python"
export OPENAI_BASE_URL="${OPENAI_BASE_URL:-http://127.0.0.1:11434/v1}"
if [[ "$OPENAI_BASE_URL" = 'http://127.0.0.1:11434/v1' ]]; then export OPENAI_API_KEY="${OPENAI_API_KEY:-ollama}"; fi
: "${OPENAI_API_KEY:?请从环境变量提供兼容模型服务所需的 API 密钥}"
export OPENAI_AGENTS_DISABLE_TRACING=1
model="${RESEARCH_MODEL:-qwen3:4b-instruct-2507-q4_K_M}"
args=(--data "$data" --repeats "$repeats" --model "$model" --parallel 1 --max-output-tokens 1024)
(cd "$tmp/old/agent-service" && "$py" -m evaluation.run "${args[@]}" --out "$out/legacy")
if [[ "$suite" = final ]]; then
  cmp "$tmp/new/agent-service/uv.lock" "$tmp/final/agent-service/uv.lock"
  (cd "$tmp/new/agent-service" && "$py" -m evaluation.run "${args[@]}" --only-arm multi --out "$out/intermediate")
  (cd "$tmp/final/agent-service" && "$py" -m evaluation.run "${args[@]}" --only-arm multi --out "$out/final")
  (cd "$root/agent-service" && "$py" -m evaluation.version_comparison pack --data "$data" --legacy "$out/legacy" --intermediate "$out/intermediate" --new "$out/final" --out "$out/pack")
else
  (cd "$tmp/new/agent-service" && "$py" -m evaluation.run "${args[@]}" --only-arm multi --out "$out/new")
  (cd "$tmp/new/agent-service" && "$py" -m evaluation.version_comparison pack --data "$data" --legacy "$out/legacy" --new "$out/new" --out "$out/pack")
fi
printf '成稿已就绪。盲评时只分发 %s/pack/public 。\n' "$out"
