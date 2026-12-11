"""Generate paired blindable reports. No gold file is opened by this module."""

import argparse
import asyncio
import hashlib
import json
import os
import random
import time
from datetime import UTC
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

from .corpus import FrozenSearch, digest, lines, load_data

REPORT_INSTRUCTION = (
    "报告写作要求：每节用一至两句，内容具体，避免重复；每节建议不超过 120 个汉字。"
)


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def options():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=Path("../eval"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--case",
        action="append",
        dest="cases",
        help="Repeat to select specific case IDs",
    )
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument(
        "--team-pair",
        action="store_true",
        help="Generate the strong single-agent control and v4 team with the same caps",
    )
    p.add_argument(
        "--only-arm",
        choices=("single", "multi"),
        help="Generate only this arm for a version comparison (default: both arms)",
    )
    p.add_argument(
        "--seed",
        type=int,
        default=20261211,
        help="Arm order only; does not seed the model",
    )
    p.add_argument(
        "--parallel",
        type=int,
        default=1,
        help="Maximum concurrent generations (default 1)",
    )
    p.add_argument(
        "--resume",
        action="store_true",
        help="Reuse existing recorded attempts, including failures",
    )
    p.add_argument("--model")
    p.add_argument(
        "--api", choices=("chat_completions", "responses"), default="chat_completions"
    )
    p.add_argument("--max-model-calls", type=int, default=12)
    p.add_argument(
        "--max-output-tokens",
        type=int,
        default=1024,
        help="Equal per-model-call output cap",
    )
    p.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="Equal wall-clock cap per arm (seconds)",
    )
    return p


async def execute(args):
    from agents import set_default_openai_api
    from research.telemetry import Measurement, measurement, run_hooks
    from research.web_search import search_provider

    from .engines import CallBudget, generate_multi, generate_single

    team_pair = getattr(args, "team_pair", False)
    if team_pair:
        from research.workflow import run_research_workflow

        from .strong_control import generate_strong_single
    if (
        min(args.parallel, args.repeats, args.max_model_calls, args.timeout) < 1
        or args.timeout > 300
        or not 256 <= args.max_output_tokens <= 16384
    ):
        raise ValueError(
            "Invalid budget (timeout must be at most 300s, token cap 256..16384)"
        )
    if args.model:
        os.environ["RESEARCH_MODEL"] = args.model
    if not os.environ.get("OPENAI_API_KEY"):
        raise ValueError(
            "Set OPENAI_API_KEY (a local server may use a dummy value) before generating reports"
        )
    os.environ["MODEL_MAX_OUTPUT_TOKENS"] = str(args.max_output_tokens)
    set_default_openai_api(args.api)
    cases, docs = load_data(args.data)
    mapping = {c["id"]: c for c in cases}
    selected = sorted(set(args.cases or mapping))
    if any(c not in mapping for c in selected):
        raise ValueError("Unknown case selection")
    service = Path(__file__).resolve().parents[1]
    engine_files = ["corpus.py", "engines.py", "run.py"]
    if team_pair:
        engine_files.append("strong_control.py")
    source_files = sorted(
        [
            *service.glob("research/*.py"),
            *(service / "evaluation" / f for f in engine_files),
        ]
    )
    code_hash = hashlib.sha256(
        b"".join(
            str(p.relative_to(service)).encode() + b"\0" + p.read_bytes() + b"\0"
            for p in source_files
        )
    ).hexdigest()
    url = urlsplit(os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"))
    manifest = {
        "schema_version": 1,
        "report_instruction": REPORT_INSTRUCTION,
        "code_sha256": code_hash,
        "sdk": version("openai-agents"),
        "model": os.getenv("RESEARCH_MODEL", "deepseek-flash"),
        "api": args.api,
        "provider_host": url.hostname,
        "cases_sha256": digest(args.data / "cases.jsonl"),
        "corpus_sha256": digest(args.data / "corpus.jsonl"),
        "cases": selected,
        "repeats": args.repeats,
        "order_seed": args.seed,
        "parallel": args.parallel,
        "model_call_cap": args.max_model_calls,
        "output_tokens_per_call_cap": args.max_output_tokens,
        "wall_clock_cap_s": args.timeout,
        "query_cap": 3,
        "hits_per_query": 3,
        "hitl": False,
    }
    if team_pair:
        manifest["team_pair"] = True
    only_arm = getattr(args, "only_arm", None)
    if only_arm is not None:
        manifest["only_arm"] = only_arm
    args.out.mkdir(parents=True, exist_ok=True)
    man = args.out / "manifest.json"
    raw = args.out / "raw.jsonl"
    if man.exists() or raw.exists():
        if (
            not args.resume
            or not man.is_file()
            or json.loads(man.read_text(encoding="utf8")) != manifest
        ):
            raise ValueError(
                "Output exists or manifest differs; use a new directory (or --resume for the identical manifest)"
            )
    else:
        man.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    completed = (
        {(r["case_id"], r["repeat"], r["arm"]) for r in lines(raw)}
        if raw.exists()
        else set()
    )
    schedule = []
    rng = random.Random(args.seed)
    for i in range(1, args.repeats + 1):
        block = selected[:]
        rng.shuffle(block)
        for cid in block:
            arms = ["single", "multi"]
            rng.shuffle(arms)
            schedule.extend(
                (cid, i, arm)
                for arm in arms
                if (only_arm is None or arm == only_arm)
                and (cid, i, arm) not in completed
            )
    slots = asyncio.Semaphore(args.parallel)

    async def one(cid, i, arm):
        async with slots:
            from datetime import datetime

            started = datetime.now(UTC).isoformat()
            frozen = FrozenSearch(docs[cid])
            cap = CallBudget(args.max_model_calls)
            obs = Measurement()
            m = measurement.set(obs)
            s = search_provider.set(frozen)
            h = run_hooks.set(cap)
            t = time.perf_counter()
            row = {
                "case_id": cid,
                "category": mapping[cid]["category"],
                "arm": arm,
                "repeat": i,
                "started_at": started,
            }
            try:
                async with asyncio.timeout(args.timeout):
                    question = mapping[cid]["question"] + "\n" + REPORT_INSTRUCTION
                    if team_pair and arm == "single":
                        result, details = await generate_strong_single(
                            question, args.max_model_calls
                        )
                    elif team_pair:
                        response = await run_research_workflow(question, profile="v4")
                        details = response.model_dump(mode="json")
                        result = details.pop("result")
                    elif arm == "single":
                        result, details = await generate_single(
                            question, args.max_model_calls
                        )
                    else:
                        result, details = await generate_multi(question)
                row.update(status="ok", report=result, details=details)
            except Exception as exc:  # noqa: BLE001 -- record failed trials and continue the paired batch
                # Persist typed errors and stage, never provider body/API credentials.
                row.update(
                    status="failed",
                    error={
                        "type": type(exc).__name__,
                        "code": getattr(exc, "code", None),
                        "stage": getattr(exc, "stage", None),
                    },
                )
            finally:
                row.update(
                    duration_s=round(time.perf_counter() - t, 3),
                    model_calls=cap.count,
                    search_queries=len(frozen.history),
                    rejected_searches=frozen.denied,
                    search_history=frozen.history,
                    usage=obs.payload(),
                )
                run_hooks.reset(h)
                search_provider.reset(s)
                measurement.reset(m)
            with raw.open("a", encoding="utf-8") as handle:
                handle.write(dump(row) + "\n")
            print(
                f"[eval] {cid} {i} {arm} {row['status']} {row['duration_s']}s",
                flush=True,
            )

    await asyncio.gather(*(one(*x) for x in schedule))


def main():
    asyncio.run(execute(options().parse_args()))


if __name__ == "__main__":
    main()
