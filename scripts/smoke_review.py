#!/usr/bin/env python3
"""Run one live plan review via the Go API. Uses real provider calls in a live configuration."""
import argparse
import copy
import json
import os
from pathlib import Path
import secrets
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def require(test, message):
    if not test:
        raise RuntimeError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--question", default="请根据 Python 官方文档调研 pathlib 与 os.path 操作路径时的区别，说明适用场景和边界。")
    parser.add_argument("--edited-query", default="Python docs pathlib Path.resolve 与 os.path.abspath 符号链接 区别")
    parser.add_argument("--timeout", type=int, default=960, help="Maximum seconds per waiting phase")
    parser.add_argument("--output", type=Path, help="Optional local JSON with task, approval, usage, report and runs")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    token = None

    def call(path, payload=None, method=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = Request(base + path, data=None if payload is None else json.dumps(payload).encode(), headers=headers, method=method)
        try:
            with urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except HTTPError as e:
            raise RuntimeError(f"{path} returned {e.code}: {e.read(1024).decode(errors='replace')}") from None

    def wait(task_path, wanted):
        end = time.monotonic() + args.timeout
        seen = None
        while time.monotonic() < end:
            task = call(task_path)
            status = task["status"]
            if status != seen:
                print(f"{task['id']}  {status}", flush=True)
                seen = status
            if status == wanted:
                return task
            if status in {"cancelled", "failed", "succeeded"}:
                raise RuntimeError(f"unexpected status {status} {task.get('error_code','')} {task.get('error_message','')}")
            time.sleep(1)
        raise TimeoutError(f"timed out waiting for {wanted}: {task_path}")

    require(call("/health").get("async_tasks"), "Enable MySQL/Redis and the Worker first.")
    email, password = os.environ.get("REVIEW_EMAIL"), os.environ.get("REVIEW_PASSWORD")
    require(bool(email) == bool(password), "REVIEW_EMAIL and REVIEW_PASSWORD must be set together.")
    if not email:
        email, password = f"q14-{secrets.token_hex(8)}@example.test", secrets.token_urlsafe(20)
        call("/api/auth/register", {"email": email, "password": password})
    token = call("/api/auth/login", {"email": email, "password": password})["access_token"]
    task = call("/api/tasks", {"mode": "research", "query": args.question, "review_plan": True})
    url = "/api/tasks/" + task["task_id"]
    wait(url, "awaiting_review")
    before = call(url + "/review")
    require(call(url + "/review") == before, "Reload did not return the same pending plan.")
    require(before.get("decision", "") == "" and "approved" not in before, "Unexpected pre-existing decision.")
    attempts = call(url + "/attempts")["items"]
    require(all(r["stage"] == "planner" for a in attempts for r in a.get("runs", [])), "Search/writing ran before review.")
    require(any(r["stage"] == "planner" for a in attempts for r in a.get("runs", [])), "Planner stage missing.")
    require(all((u.get("usage") or {}).get("search_calls", 0) == 0 for u in call(url+"/usage")["items"]), "Search called before approval.")
    plan = copy.deepcopy(before["original"])
    plan["searches"][0] = {"query": args.edited_query, "reason": "按用户指定的子问题检索一手资料"}
    approval = {"version": before["version"], "plan": plan}
    call(url + "/review", approval)
    call(url + "/review", approval)
    done = wait(url, "succeeded")
    review, report, runs = call(url + "/review"), call(url + "/report"), call(url + "/runs")["items"]
    require(review["decision"] == "edited" and review["approved"] == plan, "Approved plan mismatch.")
    require(report["plan"] == plan and report["result"].strip(), "Report was not generated with the approved plan.")
    require(args.edited_query in [item["query"] for item in report["search"]["tasks"]], "Edited query was not dispatched.")
    stages = [r["stage"] for r in runs]
    require(stages.count("planner") == 1 and "search" in stages and "writer" in stages, f"Unexpected completed stage sequence: {stages}")
    kinds = {m["kind"] for m in report["messages"]}
    require({"plan.review_requested", "plan.approved", "search.assigned", "evidence.ready", "report.drafted"} <= kinds, "Incomplete handoff trace.")
    require(all(m["task_id"] == done["id"] for m in report["messages"]), "Message belongs to the wrong task.")
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8") as out:
            json.dump({"task": done, "review": review, "report": report, "runs": runs, "usage": call(url+"/usage")},out, ensure_ascii=False, indent=2)
    print("PASS  原计划、修改版本、检索子问题、执行记录、消息链均已核对。")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, TimeoutError) as e:
        sys.exit(str(e))
