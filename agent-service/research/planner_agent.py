import asyncio

from agents import Agent

from research.schemas import SearchPlan, validate_search_plan
from research.timeouts import PLANNER_TIMEOUT
from research.telemetry import run_agent


planner_agent = Agent(
    name="Research Planner",
    instructions=(
        "把用户的研究问题转换成网页搜索计划。目标是逐项回答用户实际提出的问题。"
        "goal 简短保留研究对象、限制和需要作出的判断。简单题用两项互补检索；涉及跨文件的计算、多个对象或冲突，使用三项，分别定位事实记录、适用规则和例外或后续确认。"
        "每条查询应当能单独命中不同标题，避免反复重复题名，禁止给同义词换序来凑数。query 使用简明关键词；第一项覆盖核心对象、所问关系与条件，另一项定位例外、另一对象或用于计算的数据。"
        "reason 写清这条资料要回答原问题中的哪一项。"
        "原题未提供的年份、政策、数值、机构、因果结论均不得自行加入。写作格式不作为检索主题。"
        "在用户提供材料的任务中优先使用题中原词；开放网络调研优先寻找能支持判断的一手资料。"
        "仅作检索计划，不回答问题。"
    ),
    model="deepseek-flash",
    output_type=SearchPlan,
)


async def create_plan(query: str) -> SearchPlan:
    query = query.strip()

    if not query:
        raise ValueError("研究问题不能为空")

    print("[planner] 开始生成搜索计划", flush=True)

    async with asyncio.timeout(PLANNER_TIMEOUT):
        result = await run_agent(
            planner_agent,
            query,
            max_turns=3,
        )

    # 确认 SDK 返回的是 SearchPlan 对象。
    plan = result.final_output_as(
        SearchPlan,
        raise_if_incorrect_type=True,
    )

    validate_search_plan(plan)

    print(
        f"[planner] 规划完成，共 {len(plan.searches)} 个搜索任务",
        flush=True,
    )

    return plan
