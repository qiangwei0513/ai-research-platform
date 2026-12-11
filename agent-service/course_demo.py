"""Optional local reviewer app. Use the normal main:app for unrestricted web research."""

from pathlib import Path

from agents import set_default_openai_api

from evaluation.corpus import FrozenSearch, load_data
from main import app as research_app
from research.web_search import search_provider

import json
import os
from starlette.responses import JSONResponse

ROOT = Path(__file__).resolve().parents[1]
cases, documents = load_data(ROOT / "eval")
by_question = {case["question"]: case["id"] for case in cases}
set_default_openai_api(os.environ.get("COURSE_MODEL_API", "chat_completions"))


async def app(scope, receive, send):
    """Only the 12 published prompts use a request-local document set; never read gold."""
    if scope["type"] != "http":
        return await research_app(scope, receive, send)
    if scope["path"] == "/demo/cases" and scope["method"] == "GET":
        return await JSONResponse(cases)(scope, receive, send)
    if (
        scope["path"] not in {"/research", "/research/review"}
        or scope["method"] != "POST"
    ):
        return await research_app(scope, receive, send)
    body = bytearray()
    while True:
        msg = await receive()
        if msg["type"] == "http.disconnect":
            return
        body.extend(msg.get("body", b""))
        if len(body) > 64 * 1024:
            return await JSONResponse({"detail": "Request too large"}, 413)(
                scope, receive, send
            )
        if not msg.get("more_body", False):
            break
    try:
        payload = json.loads(body)
        cid = by_question.get(payload["query"].strip())
    except (UnicodeError, TypeError, ValueError, KeyError, AttributeError):
        cid = None
    if cid is None:
        return await JSONResponse(
            {
                "detail": "课程演示只接受 eval/cases.jsonl 的原题。正式联网请启动 main:app。"
            },
            422,
        )(scope, receive, send)

    consumed = False

    async def replay():
        nonlocal consumed
        if not consumed:
            consumed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}
        return await receive()

    token = search_provider.set(FrozenSearch(documents[cid]))
    try:
        return await research_app(scope, replay, send)
    finally:
        search_provider.reset(token)
