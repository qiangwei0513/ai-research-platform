"""Resource-matched single role: same conversation, source encoding, solver and output guard as v4."""

import asyncio

from agents.exceptions import ModelBehaviorError
from openai import OpenAIError
from pydantic import ValidationError
from research.claim_team import (
    CALCULATION_INSTRUCTIONS,
    CHECK,
    LEAD,
    WRITE,
    AnswerText,
    CheckedNotes,
    clean_notes,
    compose_payload,
    encode,
    finish_composition,
)
from research.team_evidence import Memo, evidence_passages, readable_sources
from research.telemetry import run_agent
from research.writer_agent import prepare_sources, render_report

from .engines import SingleContext, single_agent


# The agent identity/name is unchanged; cloning selects the response schema for this turn.
async def generate_strong_single(question, calls):
    state = SingleContext()
    base = single_agent.clone(
        instructions=single_agent.instructions
        + "允许根据同一问题查齐核心事实、适用条款和潜在的反例。"
    )
    retrieved = await run_agent(
        base,
        f"检索阶段。研究问题：{question}\n请查询所需资料，然后简短确认。",
        context=state,
        max_turns=calls,
    )
    conversation = retrieved.to_input_list()
    bundle = state.bundle()
    src = prepare_sources(bundle)
    passages = evidence_passages(src)
    material = encode(
        {"question": question, "sources": readable_sources(src, passages)}
    )
    conversation.append(
        {"role": "user", "content": "核对资料并独立准备答案与计算。" + material}
    )
    checker = base.clone(
        tools=[],
        output_type=CheckedNotes,
        instructions="你仍是同一位研究助手。" + LEAD + CHECK + CALCULATION_INSTRUCTIONS,
    )
    try:
        async with asyncio.timeout(50):
            result = await run_agent(checker, conversation, context=state, max_turns=1)
        notes = clean_notes(
            result.final_output_as(CheckedNotes, raise_if_incorrect_type=True),
            passages,
            src,
        )
        conversation = result.to_input_list()
    except (TimeoutError, ModelBehaviorError, ValidationError, OpenAIError):
        notes = Memo(available=False)
    # Keep actual preceding turns and the same source excerpts, computed results and writer rules.
    final = base.clone(
        tools=[], output_type=AnswerText, instructions="你仍是同一位研究助手。" + WRITE
    )
    final_material = compose_payload(question, src, passages, [notes])
    # The inline evidence table is already in the previous user turn. Keep the conversation
    # intact without repeating the longest input a third time.
    final_material.pop("sources")
    conversation.append(
        {
            "role": "user",
            "content": "定稿。沿用上文证据句编号。" + encode(final_material),
        }
    )

    async def produce(feedback):
        items = (
            conversation
            if feedback is None
            else conversation + [{"role": "user", "content": encode(feedback)}]
        )
        out = await run_agent(final, items, context=state, max_turns=1)
        return out.final_output_as(AnswerText, raise_if_incorrect_type=True)

    draft, review = await finish_composition(produce, question, src, passages, [notes])
    return render_report(draft, src, bundle), {
        "search": bundle.model_dump(mode="json"),
        "composition_check": review.model_dump(mode="json"),
        "self_check": notes.model_dump(mode="json"),
    }
