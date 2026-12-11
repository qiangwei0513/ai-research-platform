#!/usr/bin/env bash
# Reproduce the frozen four-arm comparison and keep generation separate from rating.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd -P)"
usage() {
  cat <<'EOF'
用法
  bash scripts/run_v4_comparison.sh check
  bash scripts/run_v4_comparison.sh generate 新运行目录
  bash scripts/run_v4_comparison.sh score 运行目录 第一份评分.csv 第二份评分.csv [新汇总目录]

check 离线核对版本、依赖锁与文件路径。generate 依次调用本机 Ollama，再制作匿名包。
score 从两份独立填写的表生成 scores.json 与 paired-summary.{json,md}，无需模型。
EOF
}
fail() { printf '%s\n' "$*" >&2; exit 2; }
case "${1:-}" in
  -h|--help|help) usage; exit 0 ;;
  check) [[ $# -eq 1 ]] || { usage >&2; exit 2; } ;;
  generate) [[ $# -eq 2 ]] || { usage >&2; exit 2; } ;;
  score) [[ $# -eq 4 || $# -eq 5 ]] || { usage >&2; exit 2; } ;;
  *) usage >&2; exit 2 ;;
esac
mode=$1
versions="$root/eval/results-v4/experiment-versions.json"
if [[ $mode = score ]]; then
  run="$(cd "$2" && pwd -P)"
  versions="$run/experiment-versions.json"
fi
[[ -f $versions ]] || fail "缺少冻结提交清单 $versions"
commits="$(python3 - "$versions" <<'PY'
import json, re, sys
from pathlib import Path
config = json.loads(Path(sys.argv[1]).read_bytes())
values = [config.get(k) for k in ("legacy_commit", "team_commit", "data_commit")]
if not all(isinstance(v, str) and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", v) for v in values):
    sys.exit("三个冻结版本均须填写完整的 Git 提交哈希")
print(*values)
PY
)"
read -r legacy team data_rev <<< "$commits"
[[ $legacy != "$team" ]] || fail '旧版与新版生成代码不能是同一提交。'
for rev in "$legacy" "$team" "$data_rev"; do
  [[ "$(git -C "$root" cat-file -t "$rev")" = commit ]] || fail "缺少冻结提交 $rev"
done
suite=eval/holdout-v4
for file in cases.jsonl corpus.jsonl gold.jsonl; do
  git -C "$root" cat-file -e "$data_rev:$suite/$file"
done
for rev in "$legacy" "$team"; do
  git -C "$root" cat-file -e "$rev:agent-service/evaluation/run.py"
  git -C "$root" cat-file -e "$rev:agent-service/pyproject.toml"
done
git -C "$root" cat-file -e "$team:agent-service/evaluation/strong_control.py"
git -C "$root" cat-file -e "$team:agent-service/evaluation/version_comparison.py"
lock_old="$(git -C "$root" rev-parse --verify "$legacy:agent-service/uv.lock")"
lock_new="$(git -C "$root" rev-parse --verify "$team:agent-service/uv.lock")"
[[ $lock_old = "$lock_new" ]] || fail '两版 uv.lock 不一致，未开始生成。'
if [[ $mode = check ]]; then
  printf '冻结提交、依赖锁和题集路径核对通过。\nlegacy %s\nteam   %s\ndata   %s\n' "$legacy" "$team" "$data_rev"
  exit 0
fi

# Never use the working tree for either generator, the blind packer, or the data.
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
archive_into() {
  local destination=$1 revision=$2
  shift 2
  mkdir -p "$destination"
  git -C "$root" archive "$revision" -- "$@" | tar -x -C "$destination"
}
data="$scratch/$suite"
archive_into "$scratch/team" "$team" agent-service
archive_into "$scratch" "$data_rev" "$suite/cases.jsonl" "$suite/corpus.jsonl"
if [[ $mode = generate ]]; then
  [[ ! -e $2 && ! -L $2 ]] || fail "已有目标 $2，请使用新目录。"
  command -v uv >/dev/null || fail '生成需要 uv 以安装冻结依赖。'
  archive_into "$scratch/legacy" "$legacy" agent-service
  # An inherited uv target or PYTHONPATH must not redirect the archived code.
  unset PYTHONPATH PYTHONHOME VIRTUAL_ENV UV_PROJECT_ENVIRONMENT
  (cd "$scratch/team/agent-service" && uv sync --locked)
  py="$scratch/team/agent-service/.venv/bin/python"
  export OPENAI_BASE_URL="${OPENAI_BASE_URL:-http://127.0.0.1:11434/v1}"
  export OPENAI_API_KEY="${OPENAI_API_KEY:-ollama}"
  export ENABLE_OPENAI_TRACING=0 OPENAI_AGENTS_DISABLE_TRACING=1
  export RESEARCH_MODEL=qwen3:4b-instruct-2507-q4_K_M
  unset RESEARCH_FLOW_PROFILE
  args=(--data "$data" --repeats 1 --parallel 1 --seed 20261211 --model "$RESEARCH_MODEL"
        --api chat_completions --max-model-calls 12 --max-output-tokens 1024 --timeout 300)

  # GET only. Fail before generation if the prescribed model is not installed.
  ollama_info() {
    "$py" - <<'PY'
import json, os, sys
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen
parts = urlsplit(os.environ["OPENAI_BASE_URL"])
if parts.scheme not in ("http", "https") or not parts.hostname or parts.path.rstrip("/") != "/v1":
    sys.exit("OPENAI_BASE_URL 须指向 Ollama 的兼容 API，如 http://127.0.0.1:11434/v1")
base = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
def get(path):
    with urlopen(base + path, timeout=10) as response:
        return json.load(response)
model = os.environ["RESEARCH_MODEL"]
rows = [r for r in get("/api/tags")["models"] if r.get("name") == model]
if len(rows) != 1 or not rows[0].get("digest"):
    sys.exit(f"Ollama 中没有可验证的模型 {model}")
print(json.dumps({"provider_host": parts.hostname, "model": model, "model_digest": rows[0]["digest"],
                  "ollama_version": get("/api/version")["version"]}, indent=2))
PY
  }
  stamp="$(ollama_info)"
  mkdir -p "$(dirname "$2")" && mkdir "$2"
  run="$(cd "$2" && pwd -P)"
  cp "$versions" "$run/experiment-versions.json"
  printf '%s\n' "$stamp" > "$run/model-environment.json"
  (cd "$scratch/legacy/agent-service" && "$py" -m evaluation.run "${args[@]}" --out "$run/legacy")
  [[ "$(ollama_info)" = "$stamp" ]] || fail '两批次之间 Ollama 或权重发生变化。'
  (cd "$scratch/team/agent-service" && "$py" -m evaluation.run "${args[@]}" --team-pair --out "$run/team")
  [[ "$(ollama_info)" = "$stamp" ]] || fail '执行期间 Ollama 或权重发生变化。'
  # Gold enters the data directory only after both generation processes exit.
  archive_into "$scratch" "$data_rev" "$suite/gold.jsonl"
  (cd "$scratch/team/agent-service" && "$py" -m evaluation.version_comparison pack --team-pair \
    --data "$data" --legacy "$run/legacy" --new "$run/team" --out "$run/pack")
  printf '已生成匿名包，只向两位评阅者分别分发 %s/pack/public/ 。\n' "$run"
else
  # Re-scoring needs only the standard library. Resolve relative CSV paths before cd.
  csv_a="$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve(strict=True))' "$3")"
  csv_b="$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve(strict=True))' "$4")"
  dest="$run"
  if [[ $# -eq 5 ]]; then
    [[ ! -e $5 && ! -L $5 ]] || fail "已有目标 $5，请使用新目录。"
    dest="$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve())' "$5")"
    case "$dest/" in "$run/pack/"*) fail '请在匿名包以外保存结果。' ;; esac
    mkdir -p "$(dirname "$dest")" && mkdir "$dest"
  fi
  for name in scores.json paired-summary.json paired-summary.md; do
    [[ ! -e $dest/$name && ! -L $dest/$name ]] || fail "拒绝覆盖 $dest/$name"
  done
  unset PYTHONPATH PYTHONHOME
  archive_into "$scratch" "$data_rev" "$suite/gold.jsonl"
  (cd "$scratch/team/agent-service" && python3 -m evaluation.version_comparison score \
    --data "$data" --pack "$run/pack" --rater "$csv_a" --rater "$csv_b" --out "$dest/scores.json")
  python3 "$root/scripts/v4_paired_summary.py" --scores "$dest/scores.json" --cases "$data/cases.jsonl" --out-dir "$dest"
fi
