"""Audit actual source-linked handoffs in successful v2 generations. Reads no gold."""

import json
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit


def check(path):
    stats = Counter()
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["arm"] != "multi":
            raise ValueError("需提供新版 multi 单组的 raw.jsonl")
        stats["attempts"] += 1
        if row["status"] != "ok":
            stats["failed"] += 1
            continue
        details = row["details"]
        bundle = details["search"]
        prepared = []
        for source in bundle["sources"]:
            url = source["url"].strip()
            u = urlsplit(url)
            parts = [s.strip()[:900] for s in source["snippets"] if s.strip()][:2]
            if (
                u.scheme in {"https", "http"}
                and u.netloc
                and parts
                and not any(c.isspace() or c in "<>" for c in url)
            ):
                prepared.append(parts)
            if len(prepared) == 9:
                break
        rev = bundle["evidence_review"]
        if not rev["records"]:
            raise ValueError("成稿缺少证据记录")
        messages = {m["message_id"]: m for m in details["messages"]}
        for kind in ("evidence.collected", "evidence.ready", "report.drafted"):
            if (
                len(
                    [
                        m
                        for m in messages.values()
                        if m["kind"] == kind and m["version"] == "2.0"
                    ]
                )
                != 1
            ):
                raise ValueError("缺少 v2 消息 " + kind)
        by_kind = {m["kind"]: m for m in messages.values()}
        if (
            set(by_kind["evidence.collected"]["parents"])
            != {
                m["message_id"]
                for m in messages.values()
                if m["kind"] == "search.returned"
            }
            or by_kind["evidence.ready"]["parents"]
            != [by_kind["evidence.collected"]["message_id"]]
            or by_kind["report.drafted"]["parents"]
            != [by_kind["evidence.ready"]["message_id"]]
        ):
            raise ValueError("消息父子关系不一致")
        for r in rev["records"]:
            i = r["source_id"]
            if not (
                0 < i <= len(prepared)
                and r["quote"].strip()
                and any(r["quote"] in text for text in prepared[i - 1])
            ):
                raise ValueError(f"{row['case_id']} 的摘录不能回溯原文")
            stats["verified_records"] += 1
        for task in bundle["tasks"]:
            if task["status"] == "success" and task["executed_queries"] != [
                unicodedata.normalize("NFC", task["query"]).strip()
            ]:
                raise ValueError("实际检索词与采用的计划不符")
        stats["successful"] += 1
        stats["fallback_reports"] += int(rev["fallback"])
        stats["rejected_records"] += rev["rejected_records"]
        if row["model_calls"] > 3:
            stats["reports_over_three_calls"] += 1
    return {
        key: stats[key]
        for key in (
            "attempts",
            "successful",
            "failed",
            "verified_records",
            "fallback_reports",
            "rejected_records",
            "reports_over_three_calls",
        )
    }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("python3 scripts/audit_v2_evidence.py PATH/TO/V2/raw.jsonl")
    print(json.dumps(check(Path(sys.argv[1])), ensure_ascii=False, indent=2))
