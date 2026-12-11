"""A synthetic, persisted-API fixture. No model, corpus, Docker or network required."""

import unittest

from scripts.smoke_review import verify_v4
from scripts.tests.test_smoke_review import report


def team_report():
    question, r = report("4.0")
    messages = [m for m in r["messages"] if m["kind"] not in {"evidence.ready", "report.drafted"}]
    r["messages"] = messages

    def send(kind, sender, recipient, *parents):
        item = str(len(messages) + 1)
        messages.append(dict(kind=kind, sender=sender, recipient=recipient, parents=list(parents),
                             run_id="r", message_id=item, version="4.0"))
        return item

    collected = messages[-1]["message_id"]
    shared = send("sources.shared", "coordinator", "counter", collected)
    answers = send("answers.prepared", "analyst", "writer", collected)
    checks = send("checks.prepared", "counter", "writer", shared)
    send("team.composed", "writer", "renderer", answers, checks)
    r["search"].pop("evidence_review")
    memo = {"available": True, "rejected": 0, "findings": [{"point": "样品成本", "answer": "每份2元", "evidence_ids": [2]}], "calculations":[]}
    r["search"]["team_evidence"] = {"passages": [{"id": 1, "source_id": 1, "quote": "每份"}, {"id": 2, "source_id": 1, "quote": "2元"}],
                                  "answers": memo, "checks": {"available": True, "rejected": 0, "findings": [], "calculations": []}}
    r["result"] = "# 研究报告\n\n" + "\n\n".join(
        "## " + s + "\n\n每份2元。\n\n[1](<https://test.example>)"
        for s in ["结论", "分析", "适用条件", "局限与资料缺口"]
    ) + "\n\n## 搜索状态说明\n\n资料片段。"
    return question, r


class TeamApprovalTests(unittest.TestCase):
    def test_realized_sentence_references_map_to_a_source(self):
        q, r = team_report()
        receipt = verify_v4(r, q)
        self.assertTrue(receipt["independent_branch_parents_verified"])
        self.assertEqual(receipt["advisory_receipts"]["answers"]["sentence_references"], 1)
        self.assertEqual(receipt["rendered_source_links_verified"], 4)

    def test_rejects_wrong_parent_reference_url_version_and_unavailable_opinion(self):
        for issue in ["branch_parent", "draft_parent", "wrong_version", "passage_id", "wrong_source",
                      "unverifiable_quote", "sentence_id_as_source", "link_destination", "unavailable"]:
            with self.subTest(issue=issue):
                q, r = team_report()
                m, e = r["messages"], r["search"]["team_evidence"]
                if issue == "branch_parent":
                    m[-2]["parents"] = [m[-3]["message_id"]]
                elif issue == "draft_parent":
                    m[-1]["parents"].pop()
                elif issue == "wrong_version":
                    m[-1]["version"] = "3.0"
                elif issue == "passage_id":
                    e["answers"]["findings"][0]["evidence_ids"] = [17]
                elif issue == "wrong_source":
                    e["passages"][1]["source_id"] = 2
                elif issue == "unverifiable_quote":
                    e["passages"][0]["quote"] = "其他片段"
                elif issue == "sentence_id_as_source":
                    r["result"] = r["result"].replace("[1]", "[2]")
                elif issue == "link_destination":
                    r["result"] = r["result"].replace("test.example", "elsewhere.example")
                else:
                    e["answers"]["available"] = False
                with self.assertRaises(RuntimeError):
                    verify_v4(r, q)
