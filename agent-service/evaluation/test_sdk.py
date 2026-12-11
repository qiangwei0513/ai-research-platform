"""Offline provider integration. Scripted model responses validate wiring, never report quality."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from agents import set_default_openai_client
from openai import AsyncOpenAI

from evaluation.run import REPORT_INSTRUCTION, execute, options


class SDKIntegration(unittest.TestCase):
    def test_both_arms_through_real_sdk_and_real_workflow(self):
        calls = []

        def serve(request):
            body = json.loads(request.content)
            messages = body["messages"]
            instruction = " ".join(
                str(m.get("content", ""))
                for m in messages
                if m["role"] in ("system", "developer")
            )
            call = None
            summary = "基于片段，晚间安排仅限周一。"
            draft = {
                k: {"text": summary, "source_ids": [1]}
                for k in ("conclusion", "analysis", "applicability", "limitations")
            }
            if "转换成网页搜索计划" in instruction:
                answer = json.dumps(
                    {
                        "goal": "核对开放安排",
                        "searches": [
                            {"query": "晚间", "reason": "核对晚间安排"},
                            {"query": "周一", "reason": "核对日期"},
                        ],
                    },
                    ensure_ascii=False,
                )
            elif "独立事实编辑" in instruction:
                answer = json.dumps({"edits":[]})
            elif "可核查的原始证据" in instruction:
                answer = json.dumps({"facets": ["周一晚间"], "records": [
                    {"source_id": 1, "quote": "周一晚间开放。"}
                ]}, ensure_ascii=False)
            elif (
                "执行一个搜索任务" in instruction or "独立承担规划" in instruction
            ) and not any(m["role"] == "tool" for m in messages):
                call = {
                    "type": "function",
                    "id": "call_s",
                    "function": {
                        "name": "search_web",
                        "arguments": json.dumps({"query": "晚间"}),
                    },
                }
                answer = None
            elif "执行一个搜索任务" in instruction or (
                "独立承担规划" in instruction and body.get("tools")
            ):
                answer = summary
            else:
                answer = json.dumps(draft, ensure_ascii=False)
            calls.append(body)
            message = {"role": "assistant", "content": answer}
            if call:
                message["tool_calls"] = [call]
            return httpx.Response(
                200,
                json={
                    "object": "chat.completion",
                    "id": "chatcmpl-fixture",
                    "created": 1,
                    "model": "fixture",
                    "choices": [
                        {
                            "index": 0,
                            "message": message,
                            "finish_reason": "tool_calls" if call else "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 10,
                        "total_tokens": 20,
                    },
                },
            )

        async def scenario():
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                (root / "cases.jsonl").write_text(
                    json.dumps(
                        {
                            "id": "T",
                            "question": "周一晚间开放吗？",
                            "category": "fixture",
                        }
                    )
                )
                (root / "corpus.jsonl").write_text(
                    json.dumps(
                        {
                            "case_id": "T",
                            "id": "D",
                            "title": "开放安排",
                            "url": "https://q14.example/D",
                            "text": "周一晚间开放。",
                        }
                    )
                )
                args = options().parse_args(
                    [
                        "--data",
                        str(root),
                        "--out",
                        str(root / "out"),
                        "--repeats",
                        "1",
                        "--model",
                        "fixture",
                    ]
                )
                http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
                client = AsyncOpenAI(
                    base_url="http://fixture.invalid/v1",
                    api_key="fixture",
                    http_client=http,
                )
                try:
                    with (
                        patch.dict("os.environ", {"OPENAI_API_KEY": "fixture"}),
                        patch(
                            "research.telemetry.configure_client",
                            lambda: set_default_openai_client(
                                client, use_for_tracing=False
                            ),
                        ),
                    ):
                        await execute(args)
                finally:
                    await client.close()
                rows = [
                    json.loads(line)
                    for line in (root / "out" / "raw.jsonl").read_text().splitlines()
                ]
                self.assertEqual([r["status"] for r in rows], ["ok", "ok"], rows)
                self.assertEqual(sorted(r["model_calls"] for r in rows), [3, 4])
                multi = next(r for r in rows if r["arm"] == "multi")
                self.assertEqual(multi["search_queries"], 2)
                self.assertEqual(multi["details"]["search"]["evidence_review"]["records"][0]["quote"], "周一晚间开放。")
                self.assertFalse(multi["details"]["search"]["evidence_review"]["fallback"])
                self.assertTrue(all(r["usage"]["usage_complete"] for r in rows))
                manifest = json.loads((root / "out" / "manifest.json").read_text())
                self.assertEqual(manifest["report_instruction"], REPORT_INSTRUCTION)
                self.assertTrue(
                    any(
                        "转换成网页搜索计划" in str(c["messages"])
                        and REPORT_INSTRUCTION in str(c["messages"])
                        for c in calls
                    )
                )
                self.assertTrue(
                    any(
                        "独立承担规划" in str(c["messages"])
                        and REPORT_INSTRUCTION in str(c["messages"])
                        for c in calls
                    )
                )
                single_requests = [
                    c for c in calls if "独立承担规划" in str(c["messages"])
                ]
                self.assertTrue(
                    all(
                        not (c.get("tools") and c.get("response_format"))
                        for c in single_requests
                    )
                )
                self.assertTrue(
                    any(
                        c.get("response_format")
                        and any(m["role"] == "tool" for m in c["messages"])
                        for c in single_requests
                    )
                )
                self.assertTrue(
                    all("https://q14.example/D" in r["report"] for r in rows)
                )

        asyncio.run(scenario())
