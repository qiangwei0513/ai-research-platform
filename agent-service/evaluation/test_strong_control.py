"""Offline parity tests for the strong single-role control and v4 team.

Only run_agent is scripted. Both generations use the real frozen retrieval,
evidence indexing, calculator, mechanical checks, renderer and batch recorder.
The fixture is invented here; the test never opens an evaluation answer key.
"""

import builtins
import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from functools import partial
from pathlib import Path
from unittest.mock import patch

from agents import RunContextWrapper
from agents.exceptions import ModelBehaviorError
from agents.tool_context import ToolContext
from research.claim_team import AnswerText, CheckedNotes, Notes
from research.schemas import SearchPlan
from research.telemetry import run_hooks
from research.web_search import search_provider

from evaluation.run import REPORT_INSTRUCTION, execute, options

QUESTION = "本批抽查设备中合格的占比是多少？结果覆盖哪些批次？"
COUNTS = "本批抽查设备共25台，其中合格20台。"
QUERIES = ("抽查设备", "本批到货")
UNPUBLISHED = "fixture-private-answer-7dc3"
PRIVATE_ERROR = "sensitive-provider-body-fixture"


def payload(message):
    """Some user messages contain a short natural-language prefix."""
    return json.loads(message[message.index("{") :])


def draft(broken):
    return AnswerText.model_validate(
        {
            k: {"text": text, "evidence_ids": [1]}
            for k, text in (
                ("conclusion", "20÷25=2。" if broken else "本批设备抽查合格率为80%。"),
                ("analysis", "分子是合格的20台，分母是抽查的25台。"),
                ("applicability", "限本批到货设备。"),
                ("limitations", "未给出其他批次的抽查结果。"),
            )
        }
    )


class Turn:
    """The SDK appends assistant output when converting a result to a next-turn input."""

    def __init__(self, value, history):
        self.value = value
        self.history = deepcopy(history)

    def final_output_as(self, schema, *, raise_if_incorrect_type):
        if not raise_if_incorrect_type or not isinstance(self.value, schema):
            raise AssertionError("Unexpected scripted output schema")
        return self.value

    def to_input_list(self):
        return deepcopy(self.history)


class Script:
    def __init__(self, mode):
        self.mode = mode
        self.calls = {"single": [], "multi": []}
        self.search_history = None
        self.self_check_history = None

    async def run(self, arm, agent, prompt, **kwargs):
        role = agent.output_type
        state = kwargs.get("context")
        cap = run_hooks.get()
        # Simulate the SDK start hook so we can check actual per-attempt isolation.
        await cap.on_llm_start(None, agent, "", [])
        log = self.calls[arm]
        log.append(
            {
                "schema": role,
                "name": agent.name,
                "tools": [t.name for t in agent.tools],
                "context": state,
                "prompt": deepcopy(prompt),
                "instructions": agent.instructions,
                "max_turns": kwargs["max_turns"],
                "cap": cap,
                "output_cap": os.environ["MODEL_MAX_OUTPUT_TOKENS"],
                "provider": search_provider.get(),
            }
        )
        if role is None and arm == "single":
            # Invoke the real search tool against this attempt's frozen provider.
            (tool,) = agent.tools
            history = [{"role": "user", "content": prompt}]
            for i, query in enumerate(QUERIES):
                args = json.dumps({"query": query}, ensure_ascii=False)
                ctx = ToolContext.from_agent_context(
                    RunContextWrapper(context=state),
                    f"call-{i}",
                    agent=agent,
                    tool_name=tool.name,
                    tool_arguments=args,
                )
                results = await tool.on_invoke_tool(ctx, args)
                history += [
                    {
                        "type": "function_call",
                        "call_id": f"call-{i}",
                        "name": tool.name,
                        "arguments": args,
                    },
                    {
                        "type": "function_call_output",
                        "call_id": f"call-{i}",
                        "output": results,
                    },
                ]
            history.append({"role": "assistant", "content": "模拟工具调用完成。"})
            self.search_history = deepcopy(history)
            return Turn("ok", history)
        if role is SearchPlan and arm == "multi":
            plan = SearchPlan.model_validate(
                {
                    "goal": "核对抽查结果与适用范围",
                    "searches": [
                        {"query": q, "reason": "定位本题材料"} for q in QUERIES
                    ],
                }
            )
            return Turn(plan, [])
        if role in (Notes, CheckedNotes):
            data = payload(
                prompt[-1]["content"] if isinstance(prompt, list) else prompt
            )
            src = next(
                s
                for s in data["sources"]
                if any(COUNTS in t for _, t in s["sentences"])
            )
            sid = str(src["source"])
            eid = next(i for i, t in src["sentences"] if COUNTS in t)
            found = [
                {
                    "point": "本批合格占比",
                    "answer": "本批共抽查25台设备，合格20台。",
                    "evidence_ids": [eid],
                }
            ]
            if role is Notes:
                return Turn(Notes(findings=found), [])
            if self.mode == "unavailable-check":
                raise ModelBehaviorError(PRIVATE_ERROR)

            def operand(value, label):
                return {
                    "source_id": sid,
                    "quote": COUNTS,
                    "value": value,
                    "unit": "台",
                    "subject": label,
                }

            op = {
                "op": "percent",
                "operands": [operand("20", "合格"), operand("25", "抽查设备")],
                "population": None,
            }
            bad_op = deepcopy(op)
            bad_op["operands"][0]["value"] = "21"
            notes = CheckedNotes.model_validate(
                {"findings": found, "calculations": [op, bad_op]}
            )
            history = (
                [
                    *deepcopy(prompt),
                    {"role": "assistant", "content": notes.model_dump_json()},
                ]
                if arm == "single"
                else []
            )
            if arm == "single":
                self.self_check_history = deepcopy(history)
            return Turn(notes, history)
        if role is AnswerText:
            if self.mode == "fatal-writer":
                raise RuntimeError(PRIVATE_ERROR)
            count = sum(c["schema"] is AnswerText for c in log)
            return Turn(draft(broken=count == 1), [])
        raise AssertionError(f"Unexpected role {role!r}")


class StrongControlTests(unittest.IsolatedAsyncioTestCase):
    async def paired(self, mode="ok", *, budget=9):
        script = Script(mode)
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            out = Path(tmp) / "out"
            (data / "cases.jsonl").write_text(
                json.dumps(
                    {
                        "id": "fixture",
                        "category": "arithmetic",
                        "question": QUESTION,
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            docs = [
                {
                    "case_id": "fixture",
                    "id": "inspection",
                    "title": "设备抽查",
                    "text": COUNTS + "同一台设备只抽查一次。",
                    "url": "https://example.test/inspection",
                },
                {
                    "case_id": "fixture",
                    "id": "scope",
                    "title": "本批到货",
                    "text": "抽查范围仅覆盖本批到货设备。",
                    "url": "https://example.test/scope",
                },
            ]
            (data / "corpus.jsonl").write_text(
                "".join(json.dumps(d, ensure_ascii=False) + "\n" for d in docs),
                encoding="utf-8",
            )
            # This is an invented trap file, not the answer key for any dataset.
            (data / "gold.jsonl").write_text(UNPUBLISHED, encoding="utf-8")
            attempts = []

            def forbid_gold(orig, path, *args, **kwargs):
                if (
                    isinstance(path, (str, bytes, os.PathLike))
                    and Path(os.fsdecode(path)).name.casefold() == "gold.jsonl"
                ):
                    attempts.append(str(path))
                    raise AssertionError("Generation tried to open an answer key")
                return orig(path, *args, **kwargs)

            args = options().parse_args(
                [
                    "--team-pair",
                    "--data",
                    str(data),
                    "--out",
                    str(out),
                    "--repeats",
                    "1",
                    "--parallel",
                    "1",
                    "--max-model-calls",
                    str(budget),
                    "--max-output-tokens",
                    "777",
                    "--timeout",
                    "90",
                    "--model",
                    "offline-test",
                ]
            )
            with ExitStack() as stack:
                for module, attr in ((builtins, "open"), (io, "open"), (os, "open")):
                    stack.enter_context(
                        patch.object(
                            module, attr, partial(forbid_gold, getattr(module, attr))
                        )
                    )
                for target, arm in [
                    ("evaluation.strong_control.run_agent", "single"),
                    ("research.planner_agent.run_agent", "multi"),
                    ("research.claim_team.run_agent", "multi"),
                ]:
                    stack.enter_context(patch(target, new=partial(script.run, arm)))
                stack.enter_context(
                    patch(
                        "research.telemetry.Runner.run",
                        side_effect=AssertionError("Network model prohibited"),
                    )
                )
                stack.enter_context(
                    patch(
                        "research.web_search.request_search",
                        side_effect=AssertionError("Live search prohibited"),
                    )
                )
                stack.enter_context(patch("agents.set_default_openai_api"))
                stack.enter_context(
                    patch.dict(os.environ, {"OPENAI_API_KEY": "offline-test"})
                )
                await execute(args)
            self.assertEqual(attempts, [])
            raw = (out / "raw.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(UNPUBLISHED, raw)
            self.assertNotIn(PRIVATE_ERROR, raw)
            for calls in script.calls.values():
                for call in calls:
                    self.assertNotIn(
                        UNPUBLISHED, json.dumps(call["prompt"], ensure_ascii=False)
                    )
            rows = [json.loads(s) for s in raw.splitlines()]
            self.assertEqual(len(rows), 2)
            return (
                script,
                {r["arm"]: r for r in rows},
                json.loads((out / "manifest.json").read_text(encoding="utf-8")),
            )

    async def test_identity_history_and_independent_team_roles(self):
        script, rows, _ = await self.paired()
        self.assertEqual([r["status"] for r in rows.values()], ["ok", "ok"], rows)
        single = script.calls["single"]
        self.assertEqual(
            [c["schema"] for c in single], [None, CheckedNotes, AnswerText, AnswerText]
        )
        self.assertEqual(len({c["name"] for c in single}), 1)
        self.assertTrue(all(c["context"] is single[0]["context"] for c in single))
        self.assertEqual([c["tools"] for c in single], [["search_web"], [], [], []])
        self.assertEqual(single[1]["prompt"][:-1], script.search_history)
        self.assertEqual(single[2]["prompt"][:-1], script.self_check_history)
        self.assertEqual(single[3]["prompt"][:-1], single[2]["prompt"])
        multi = script.calls["multi"]
        self.assertEqual(
            [c["schema"] for c in multi],
            [SearchPlan, Notes, CheckedNotes, AnswerText, AnswerText],
        )
        self.assertEqual(len({c["name"] for c in multi}), 4)
        self.assertIn(multi[1]["instructions"], single[1]["instructions"])
        self.assertIn(multi[2]["instructions"], single[1]["instructions"])
        self.assertIn(multi[3]["instructions"], single[2]["instructions"])
        self.assertEqual(multi[1]["prompt"], multi[2]["prompt"])
        self.assertEqual(set(payload(multi[2]["prompt"])), {"question", "sources"})
        self.assertNotIn(single[0]["name"], {c["name"] for c in multi})

    async def test_evidence_calculations_feedback_and_output_format_match(self):
        script, rows, man = await self.paired()
        self.assertTrue(all(r["status"] == "ok" for r in rows.values()), rows)
        self.assertTrue(man["team_pair"])
        single, multi = script.calls["single"], script.calls["multi"]
        check = payload(single[1]["prompt"][-1]["content"])
        self.assertEqual(check, payload(multi[1]["prompt"]))
        self.assertEqual(check["question"], QUESTION + "\n" + REPORT_INSTRUCTION)
        self.assertEqual(sum(len(s["sentences"]) for s in check["sources"]), 3)
        self.assertTrue(
            any(t == COUNTS for s in check["sources"] for _, t in s["sentences"])
        )
        final1 = payload(single[2]["prompt"][-1]["content"])
        finaln = payload(multi[3]["prompt"])
        self.assertEqual(check["sources"], finaln["sources"])
        for k in ("question", "verified_numeric_evidence", "numeric_hints"):
            self.assertEqual(final1[k], finaln[k])
        (auto,) = final1["verified_numeric_evidence"]
        self.assertEqual(
            (auto["op"], auto["exact"], auto["unit"]), ("percent", "80", "%")
        )
        c1 = rows["single"]["details"]["self_check"]
        cn = rows["multi"]["details"]["search"]["team_evidence"]["checks"]
        self.assertEqual(c1, cn)
        self.assertEqual((len(c1["calculations"]), c1["rejected"]), (1, 1))
        self.assertEqual(c1["calculations"][0]["result"]["value"], "80")
        self.assertEqual(
            final1["notes"][0]["calculations"], finaln["notes"][1]["calculations"]
        )
        self.assertEqual(
            final1["notes"][0]["calculations"], [c1["calculations"][0]["result"]]
        )
        retry = payload(single[3]["prompt"][-1]["content"])
        self.assertEqual(retry, payload(multi[4]["prompt"])["draft_review"])
        self.assertTrue(any("20÷25=2" in msg for msg in retry["check"]))
        self.assertEqual(retry["first_draft"], draft(True).model_dump())
        self.assertEqual(
            rows["single"]["details"]["composition_check"],
            rows["multi"]["details"]["search"]["team_evidence"]["composition"],
        )
        self.assertEqual(
            rows["single"]["details"]["composition_check"]["selected"], "revision"
        )
        self.assertEqual(rows["single"]["report"], rows["multi"]["report"])
        report = rows["single"]["report"]
        for header in [
            "结论",
            "分析",
            "适用条件",
            "局限与资料缺口",
            "搜索状态说明",
            "来源",
        ]:
            self.assertIn("## " + header + "\n", report)
        self.assertIn("80%", report)
        self.assertNotIn("20÷25=2", report)
        self.assertIn("https://example.test/inspection", report)

    async def test_attempt_budgets_and_retrieved_evidence_are_matched(self):
        script, rows, man = await self.paired()
        self.assertEqual(
            (
                man["model_call_cap"],
                man["output_tokens_per_call_cap"],
                man["wall_clock_cap_s"],
                man["query_cap"],
                man["hits_per_query"],
            ),
            (9, 777, 90, 3, 3),
        )
        for arm, logs in script.calls.items():
            cap, provider = logs[0]["cap"], logs[0]["provider"]
            self.assertTrue(
                all(c["cap"] is cap and c["provider"] is provider for c in logs)
            )
            self.assertEqual((cap.maximum, provider.budget), (9, 3))
            self.assertTrue(all(c["output_cap"] == "777" for c in logs))
            self.assertEqual(rows[arm]["model_calls"], len(logs))
            self.assertTrue(
                all(
                    c["max_turns"] == 1
                    for c in logs
                    if c["schema"] in (CheckedNotes, AnswerText, Notes)
                )
            )
        self.assertIsNot(
            script.calls["single"][0]["cap"], script.calls["multi"][0]["cap"]
        )
        self.assertIsNot(
            script.calls["single"][0]["provider"], script.calls["multi"][0]["provider"]
        )
        self.assertEqual(
            rows["single"]["search_history"], rows["multi"]["search_history"]
        )
        self.assertEqual(rows["single"]["search_queries"], 2)

    async def test_each_arm_stops_at_the_same_exhausted_call_budget(self):
        _, rows, manifest = await self.paired(budget=2)
        self.assertEqual(manifest["model_call_cap"], 2)
        for row in rows.values():
            self.assertEqual((row["status"], row["model_calls"]), ("failed", 2))
            self.assertNotIn("report", row)

    async def test_unavailable_checker_preserves_shared_evidence_without_inventing_notes(
        self,
    ):
        script, rows, _ = await self.paired("unavailable-check")
        self.assertTrue(all(r["status"] == "ok" for r in rows.values()), rows)
        single = rows["single"]["details"]["self_check"]
        multi = rows["multi"]["details"]["search"]["team_evidence"]["checks"]
        self.assertEqual(single, multi)
        self.assertFalse(single["available"])
        self.assertEqual((single["findings"], single["calculations"]), ([], []))
        writer = script.calls["single"][2]["prompt"]
        self.assertEqual(writer[:-1], script.calls["single"][1]["prompt"])
        self.assertTrue(payload(writer[-1]["content"])["verified_numeric_evidence"])

    async def test_fatal_writer_errors_remain_failed_attempts_without_provider_details(
        self,
    ):
        _, rows, _ = await self.paired("fatal-writer")
        for r in rows.values():
            self.assertEqual(r["status"], "failed")
            self.assertNotIn("report", r)
            self.assertNotIn("details", r)
            self.assertIn("type", r["error"])
        self.assertEqual(rows["single"]["error"]["type"], "RuntimeError")
        self.assertEqual(
            (rows["multi"]["error"]["code"], rows["multi"]["error"]["stage"]),
            ("stage_failed", "writer"),
        )


if __name__ == "__main__":
    unittest.main()
