"""No model, database or course case is needed for the public HTTP verification."""
import unittest

from scripts.smoke_review import verify_v2, verify_v3


def report(version="3.0"):
    q = "样品成本？"
    messages = []
    def send(kind, sender, recipient, run, *parents):
        key = str(len(messages) + 1)
        messages.append(dict(message_id=key, kind=kind, sender=sender, recipient=recipient,
                             run_id=run, version=version, parents=list(parents)))
        return key
    created = send("plan.created", "planner", "coordinator", "p")
    send("plan.review_requested", "coordinator", "human", "p", created)
    approved = send("plan.approved", "human", "coordinator", "r")
    parents = []
    for _ in range(2):
        a = send("search.assigned", "coordinator", "search", "r", approved)
        parents.append(send("search.returned", "search", "coordinator", "r", a))
    c = send("evidence.collected", "coordinator", "analyst", "r", *parents)
    parent = send("evidence.ready", "analyst", "writer", "r", c)
    if version == "3.0":
        initial = send("draft.proposed", "writer", "editor", "r", parent)
        parent = send("draft.reviewed", "editor", "writer", "r", initial)
    send("report.drafted", "writer", "renderer", "r", parent)
    sources = [{"url": "ftp://test.example", "snippets": ["每份3元"]},
               {"url": "https://test.example", "snippets": ["每份2元"]}]
    proof = {"source_id": 1, "quote": "每份2元"}
    ledger = {"facets": ["成本"], "records": [dict(proof)], "fallback": False, "rejected_records": 0}
    tasks = [{"query": x, "executed_queries": [x], "status": "success"} for x in ("单价", "份数")]
    search = dict(tasks=tasks, sources=sources, evidence_review=ledger)
    if version == "3.0":
        search["editor_review"] = {
            "status": "reviewed", "edits": [{"section": "analysis", "replacement": "每份2元。",
                                             "proofs": [proof], "expression": ""}], "rejected": 0,
            "prior_sections": {"analysis": {"text": "尚无记录。", "source_ids": []}}}
    return q, {"messages": messages, "search": search,
               "plan": {"searches": [{"query": t["query"]} for t in tasks]},
               "result": "# 标题\n\n## 分析\n\n每份2元。\n\n[1](<https://test.example>)\n\n## 适用条件"}


class ApprovalSmokeTests(unittest.TestCase):
    def test_read_both_versions(self):
        for v, verify in [("2.0", verify_v2), ("3.0", verify_v3)]:
            q, r = report(v)
            result = verify(r, q)
            self.assertEqual(result["version"], v)
            if v == "3.0":
                self.assertEqual(result["rendered_replacements_verified"], 1)
                self.assertEqual(result["editor_proofs_verified"], 1)
        with self.assertRaises(RuntimeError):
            verify_v2(r, q)

    def test_wrong_source_broken_graph_prior_and_final_text(self):
        for failure in ("wrong_source", "changed_word", "bad_parent", "wrong_prior_key", "final_text", "final_citation", "unexpected_query"):
            with self.subTest(failure=failure):
                q, r = report()
                edit = r["search"]["editor_review"]["edits"][0]
                if failure == "wrong_source": edit["proofs"][0]["source_id"] = 2
                if failure == "changed_word": edit["proofs"][0]["quote"] = "每份3元"
                if failure == "bad_parent": r["messages"][-1]["parents"] = r["messages"][-2]["parents"]
                if failure == "wrong_prior_key": r["search"]["editor_review"]["prior_sections"] = {}
                if failure == "final_text": r["result"] = r["result"].replace("2元", "3元")
                if failure == "final_citation": r["result"] = r["result"].replace("https://", "http://")
                if failure == "unexpected_query": r["search"]["tasks"][0]["query"] = "其他词"
                with self.assertRaises(RuntimeError):
                    verify_v3(r, q)

    def test_no_change_and_unavailable_are_distinct(self):
        for status in ("reviewed", "unavailable"):
            q, r = report()
            r["search"]["editor_review"] = dict(status=status, edits=[], prior_sections={}, rejected=0)
            self.assertEqual(verify_v3(r, q)["editor_status"], status)
        q, r = report()
        r["search"]["editor_review"]["status"] = "unavailable"
        with self.assertRaises(RuntimeError):
            verify_v3(r, q)
