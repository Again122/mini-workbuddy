"""Hand-written plan-and-execute loop.

This module deliberately uses no Agent framework. The loop owns planning,
step iteration, simulation of tool results, and terminal event emission.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from copy import deepcopy
from typing import Any

from backend.agent.schemas import AgentEvent, EventStatus, EventType, Plan, Step
from backend.llm.client import LLMClient


MOCK_TOOL_ARTIFACTS: dict[str, dict[str, Any]] = {
    "read_csv": {
        "path": "data/sales.csv",
        "rows": 120,
        "columns": ["date", "region", "sales"],
    },
    "clean_data": {
        "rows_before": 120,
        "rows_after": 118,
        "dropped_rows": 2,
        "duplicates_removed": 1,
    },
    "summarize_data": {
        "group_by": "region",
        "metric": "sales",
        "total": 82350.0,
        "top_region": "华东",
    },
    "make_chart": {
        "chart_type": "bar",
        "path": "artifacts/sales_by_region.png",
        "series_count": 5,
    },
    "render_report": {
        "format": "markdown",
        "path": "artifacts/sales_report.md",
    },
}


class AgentLoop:
    """Execute a plan sequentially and yield contract-compliant events."""

    def __init__(self, llm_client: LLMClient, step_delay: float = 0.05) -> None:
        self._llm_client = llm_client
        self._step_delay = max(0.0, step_delay)

    async def run(self, session_id: str, task: str) -> AsyncIterator[AgentEvent]:
        """Plan a task, execute its steps, and emit SSE events in order."""

        try:
            plan = await self._llm_client.generate_plan(task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # Keep failures inside the event contract.
            yield self._error_event(session_id, f"生成计划失败：{exc}")
            return

        yield AgentEvent(
            session_id=session_id,
            type=EventType.PLAN,
            title="执行计划已生成",
            args=plan.model_dump(mode="json"),
            status=EventStatus.SUCCESS,
            message=f"共生成 {len(plan.steps)} 个执行步骤",
        )

        completed_steps: list[str] = []
        artifacts: list[dict[str, Any]] = []

        try:
            for step in plan.steps:
                yield self._step_start_event(session_id, step)

                if self._step_delay:
                    await asyncio.sleep(self._step_delay)

                artifact = self._execute_mock_tool(step)
                completed_steps.append(step.id)
                artifacts.append(artifact)
                yield AgentEvent(
                    session_id=session_id,
                    type=EventType.TOOL_RESULT,
                    step_id=step.id,
                    title=step.title,
                    tool=step.tool,
                    status=EventStatus.SUCCESS,
                    message=f"{step.title}完成",
                    artifact=artifact,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            yield self._error_event(session_id, f"执行步骤失败：{exc}")
            return

        yield AgentEvent(
            session_id=session_id,
            type=EventType.FINAL,
            title="任务完成",
            status=EventStatus.SUCCESS,
            message=f"任务已完成，共执行 {len(completed_steps)} 个步骤",
            artifact={
                "goal": plan.goal,
                "completed_steps": completed_steps,
                "artifacts": artifacts,
            },
        )

    @staticmethod
    def _step_start_event(session_id: str, step: Step) -> AgentEvent:
        return AgentEvent(
            session_id=session_id,
            type=EventType.STEP_START,
            step_id=step.id,
            title=step.title,
            tool=step.tool,
            args=deepcopy(step.args),
            status=EventStatus.RUNNING,
            message=f"正在执行：{step.title}",
        )

    @staticmethod
    def _execute_mock_tool(step: Step) -> dict[str, Any]:
        """Return deterministic mock output for a tool call."""

        artifact = MOCK_TOOL_ARTIFACTS.get(
            step.tool,
            {"tool": step.tool, "status": "mock_success"},
        )
        return deepcopy(artifact)

    @staticmethod
    def _error_event(session_id: str, message: str) -> AgentEvent:
        return AgentEvent(
            session_id=session_id,
            type=EventType.ERROR,
            title="执行失败",
            status=EventStatus.ERROR,
            message=message,
        )