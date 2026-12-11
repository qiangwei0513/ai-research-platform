#!/usr/bin/env bash
# Launch the selected multi-Agent generator without switching the working tree.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
profile="${1:-v3}"; mode="${2:-web}"
case "$profile" in v2|v3|v4|v4.1) ;; *) echo '流程版本可选 v2、v3、v4 或 v4.1' >&2; exit 2 ;; esac
case "$mode" in demo) app=course_demo:app ;; web) app=main:app ;; *) echo '入口可选 demo 或 web' >&2; exit 2 ;; esac
if (($#>=2)); then shift 2; else set --; fi
py="$root/agent-service/.venv/bin/python"
[[ -x "$py" ]] || { echo '请先在 agent-service 目录运行 uv sync --locked。' >&2; exit 1; }
appdir="$root/agent-service"
export RESEARCH_FLOW_PROFILE="$profile"
if [[ "$profile" != v2 ]]; then exec "$py" -m uvicorn --app-dir "$appdir" "$app" "$@"; fi
base=fc7f413abd296117c33d681126f1ccd54a6a0f41
if ! git -C "$root" cat-file -e "$base^{commit}" 2>/dev/null; then
  echo 'v2 使用历史提交的原版代码，需要带提交历史的仓库。离线审核包可以直接打开报告页。' >&2; exit 1
fi
tmp="$(mktemp -d)"; child=
cleanup() {
  if [[ -n "$child" ]]; then kill "$child" 2>/dev/null || true; wait "$child" 2>/dev/null || true; fi
  rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
git -C "$root" archive "$base" agent-service | tar -x -C "$tmp"
appdir="$tmp/agent-service"
# The demo shell selects a published document pool. Generator and search logic stay frozen.
cp "$root/agent-service/course_demo.py" "$appdir/course_demo.py"
ln -s "$root/eval" "$tmp/eval"
# Configuration remains local to this checkout. No credentials are copied into archives.
if [[ -f "$root/agent-service/.env" ]]; then ln -s "$root/agent-service/.env" "$appdir/.env"; fi
"$py" -m uvicorn --app-dir "$appdir" "$app" "$@" & child=$!
wait "$child"
