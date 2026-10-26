"""LLM client boundary for MiniWorkBuddy.

Stage 1 only implements the deterministic mock. The public boundary is kept
small so a real provider can be added without changing the Agent loop.
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from typing import Any

from backend.agent.schemas import Plan


MOCK_PLAN_STEPS: tuple[dict[str, Any], ...] = (
    {
        "id": "step-1",
        "title": "读取 CSV",
        "tool": "read_csv",
        "args": {"path": "data/sales.csv"},
        "reason": "获取后续清洗、统计和图表所需的基础数据",
    },
    {
        "id": "step-2",
        "title": "清洗数据",
        "tool": "clean_data",
        "args": {"input_step": "step-1", "dropna": True, "deduplicate": True},
        "reason": "移除缺失值和重复记录，保证统计结果可靠",
    },
    {
        "id": "step-3",
        "title": "统计销售额",
        "tool": "summarize_data",
        "args": {"group_by": "region", "metric": "sales"},
        "reason": "按区域汇总销售额，形成可展示的数据结论",
    },
    {
        "id": "step-4",
        "title": "生成图表",
        "tool": "make_chart",
        "args": {"input_step": "step-3", "chart_type": "bar", "x": "region", "y": "sales"},
        "reason": "将区域销售额对比转换为直观的图表",
    },
    {
        "id": "step-5",
        "title": "生成报告",
        "tool": "render_report",
        "args": {
            "input_steps": ["step-3", "step-4"],
            "format": "markdown",
            "output": "artifacts/sales_report.md",
        },
        "reason": "汇总分析结论和图表，交付最终报告",
    },
)


def build_mock_plan(goal: str) -> dict[str, Any]:
    """Build the deterministic mock plan while preserving the user goal."""

    return {"goal": goal, "steps": deepcopy(list(MOCK_PLAN_STEPS))}


class LLMClient:
    """Minimal LLM boundary with environment-selected mock mode."""

    def __init__(self, mock: bool | None = None) -> None:
        if mock is None:
            mock = os.getenv("LLM_MOCK", "").strip() == "1"
        self.mock = mock

    async def complete(self, prompt: str) -> str:
        """Return a raw JSON planning response for the supplied goal."""

        if not self.mock:
            raise RuntimeError(
                "No real LLM provider is configured in stage 1; set LLM_MOCK=1"
            )
        return json.dumps(build_mock_plan(prompt), ensure_ascii=False)

    async def generate_plan(self, goal: str) -> Plan:
        """Generate and validate a typed plan."""

        raw_plan = await self.complete(goal)
        return Plan.model_validate_json(raw_plan)

    async def plan(self, goal: str) -> Plan:
        """Alias for callers that prefer the shorter planning method name."""

        return await self.generate_plan(goal)