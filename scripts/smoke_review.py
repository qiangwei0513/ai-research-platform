#!/usr/bin/env python3
"""Run one live plan review via the Go API. Uses real provider calls in a live configuration."""
import argparse
import copy
import html
import json
import os
from pathlib import Path
import secrets
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from urllib.parse import urlsplit
from unicodedata import normalize


def require(test, message):
    if not test:
        raise RuntimeError(message)


SECTION_TITLES = {"conclusion": "结论", "analysis": "分析", "applicability": "适用条件", "limitations": "局限与资料缺口"}


def numbered_sources(sources):
    numbered = []
    for source in sources:
        address = source["url"].strip()
        parsed = urlsplit(address)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or any(c.isspace() or c in "<>" for c in address):
            continue
        fragments = [v.strip()[:900] for v in source["snippets"] if v.strip()][:2]
        if fragments:
            numbered.append((address, fragments))
        if len(numbered) == 9:
            break
    return numbered


def original_quote(number, quote, numbered):
    return (type(number) is int and 1 <= number <= len(numbered) and isinstance(quote, str)
            and bool(quote.strip()) and any(quote in part for part in numbered[number - 1][1]))


def verify_edits(report, numbered):
    receipt = report["search"].get("editor_review") or {}
    status, edits, rejected, prior = (receipt.get(k) for k in ("status", "edits", "rejected", "prior_sections"))
    require(status in ("reviewed", "unavailable") and isinstance(edits, list) and len(edits) <= 4
            and type(rejected) is int and rejected >= 0 and isinstance(prior, dict), "Incomplete editor receipt.")
    require(status != "unavailable" or not edits, "Unavailable editor cannot have applied edits.")
    sections = [e["section"] for e in edits]
    require(all(k in SECTION_TITLES for k in sections) and len(sections) == len(set(sections))
            and set(prior) == set(sections), "Prior sections do not correspond to the accepted edits.")
    proof_count = 0
    for e in edits:
        original = prior[e["section"]]
        require(isinstance(original.get("text"), str) and original["text"].strip()
                and isinstance(original.get("source_ids"), list)
                and all(type(i) is int for i in original["source_ids"]), "Missing original draft section.")
        require(isinstance(e.get("replacement"), str) and e["replacement"].strip()
                and isinstance(e.get("proofs"), list) and 1 <= len(e["proofs"]) <= 8
                and isinstance(e.get("expression"), str), "Incomplete accepted edit.")
        ids = []
        for proof in e["proofs"]:
            q = proof.get("quote")
            number = proof.get("source_id")
            require(isinstance(q, str) and 2 <= len(q.strip()) <= 280 and original_quote(number, q.strip(), numbered),
                    "Editor proof does not match its numbered source.")
            if number not in ids:
                ids.append(number)
            proof_count += 1
        # The Go API exposes Markdown plus the receipt, rather than separate final
        # structured sections. Check the complete corresponding rendered section.
        body = html.escape(e["replacement"].strip(), quote=False).replace("\\", "\\\\")
        for char in "`*_{}[]()#+-.!|":
            body = body.replace(char, "\\" + char)
        heading = "## " + SECTION_TITLES[e["section"]]
        required = heading + "\n\n" + body + "\n\n" + " ".join(f"[{i}](<{numbered[i - 1][0]}>)" for i in ids)
        require("\n\n" + required + "\n\n## " in report["result"],
                "Final report section or its citation links differ from the accepted edit.")
    return {"editor_status": status, "edits_accepted": len(edits), "edits_rejected": rejected,
            "prior_sections_verified": len(prior), "editor_proofs_verified": proof_count,
            "rendered_replacements_verified": len(edits)}


def verify_version(report, question, version):
    """Verify a persisted Go report, including the handoffs of its actual protocol version."""
    search = report["search"]
    tasks = search["tasks"]
    require([t["query"] for t in tasks] == [s["query"] for s in report["plan"]["searches"]],
            "Stored branch queries differ from the approved plan.")
    for item in tasks:
        expected = normalize("NFC", item["query"]).strip()
        require(item["status"] == "success" and item["executed_queries"] == [expected],
                "The returned search did not execute exactly the approved query.")
    numbered = numbered_sources(search["sources"])
    ledger = search.get("evidence_review") or {}
    records = ledger.get("records") or []
    require(1 <= len(records) <= 36, "No bounded evidence records found.")
    for record in records:
        number, quote = record["source_id"], record["quote"]
        require(original_quote(number, quote, numbered), "Evidence does not match its numbered source.")
    facets = ledger.get("facets") or []
    require(1 <= len(facets) <= 6 and all(s and s in question for s in facets), "Facet is absent from the question.")
    require(type(ledger.get("fallback")) is bool and type(ledger.get("rejected_records")) is int
            and ledger["rejected_records"] >= 0, "Evidence fallback state is missing.")
    messages = report["messages"]
    require(all(m["version"] == version for m in messages), "Unexpected handoff version.")
    require(len({m["message_id"] for m in messages}) == len(messages), "Duplicate message identifier.")
    def group(kind):
        return [m for m in messages if m["kind"] == kind]
    def one(kind):
        found = group(kind)
        require(len(found) == 1, f"Expected one {kind} message.")
        return found[0]
    created, requested, approved = (one(k) for k in ("plan.created", "plan.review_requested", "plan.approved"))
    assigned, returned = group("search.assigned"), group("search.returned")
    collected, ready, draft = (one(k) for k in ("evidence.collected", "evidence.ready", "report.drafted"))
    require(not created["parents"] and requested["parents"] == [created["message_id"]] and not approved["parents"],
            "Incorrect root or review parent.")
    require(created["run_id"] == requested["run_id"] != approved["run_id"]
            and all(m["run_id"] == approved["run_id"] for m in [*assigned, *returned, collected, ready, draft]),
            "Review and resume should have separate, internally consistent run IDs.")
    require(len(assigned) == len(returned) == len(tasks)
            and all(m["parents"] == [approved["message_id"]] for m in assigned)
            and all(len(m["parents"]) == 1 for m in returned)
            and {m["parents"][0] for m in returned} == {m["message_id"] for m in assigned},
            "Search branches do not match approved dispatch.")
    require(len(collected["parents"]) == len(returned) and set(collected["parents"]) == {m["message_id"] for m in returned}
            and ready["parents"] == [collected["message_id"]], "Incomplete evidence handoff chain.")
    require([(m["sender"], m["recipient"]) for m in (collected, ready, draft)]
            == [("coordinator", "analyst"), ("analyst", "writer"), ("writer", "renderer")], "Unexpected evidence or final roles.")
    verification = {"version": version, "executed_queries_verified": len(tasks), "sources_numbered": len(numbered),
                    "excerpts_verified_against_numbered_source": len(records), "facets_verified": len(facets),
                    "fallback": ledger["fallback"], "rejected_records": ledger["rejected_records"],
                    "separate_runs": True, "evidence_handoff_parents_verified": True}
    if version == "3.0":
        proposed, reviewed = one("draft.proposed"), one("draft.reviewed")
        require(proposed["run_id"] == reviewed["run_id"] == approved["run_id"]
                and proposed["parents"] == [ready["message_id"]] and reviewed["parents"] == [proposed["message_id"]]
                and draft["parents"] == [reviewed["message_id"]], "Incomplete editor handoff chain.")
        require([(m["sender"], m["recipient"]) for m in (proposed, reviewed)] == [("writer", "editor"), ("editor", "writer")],
                "Unexpected editor roles.")
        verification.update(verify_edits(report, numbered), editor_handoff_parents_verified=True)
    else:
        require(not group("draft.proposed") and not group("draft.reviewed") and draft["parents"] == [ready["message_id"]],
                "Unexpected v2 draft handoff.")
    return verification


def verify_v2(report, question):
    return verify_version(report, question, "2.0")


def verify_v3(report, question):
    return verify_version(report, question, "3.0")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--question", default="请根据 Python 官方文档调研 pathlib 与 os.path 操作路径时的区别，说明适用场景和边界。")
    parser.add_argument("--edited-query", default="Python docs pathlib Path.resolve 与 os.path.abspath 符号链接 区别")
    parser.add_argument("--timeout", type=int, default=960, help="Maximum seconds per waiting phase")
    parser.add_argument("--output", type=Path, help="Optional local JSON with task, approval, usage, report and runs")
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--require-v3", action="store_true", help="Check approved queries, original evidence, editor handoffs, prior sections, accepted proofs and final text")
    checks.add_argument("--require-v2", action="store_true", help="Check direct retrieval, numbered original excerpts and the complete v2 message graph")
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
    before_usage = call(url+"/usage")
    require(all((u.get("usage") or {}).get("search_calls", 0) == 0 for u in before_usage["items"]), "Search called before approval.")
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
    verification = {}
    if args.require_v3:
        verification = verify_v3(report, args.question)
    elif args.require_v2:
        verification = verify_v2(report, args.question)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8") as out:
            json.dump({"task": done, "review": review, "report": report, "runs": runs, "usage": call(url+"/usage"), "before_approval": {"review": before, "attempts": attempts, "usage": before_usage}, "verification": verification},out, ensure_ascii=False, indent=2)
    print("PASS  原计划、修改版本、检索子问题、执行记录、消息链均已核对。")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, TimeoutError) as e:
        sys.exit(str(e))
