"""Hand-written plan, confirm, execute, and replan loop.

No Agent framework is used. Every state transition is explicit in this module.
"""

from __future__ import annotations

import asyncio
import json
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from copy import deepcopy
from typing import Any

from backend.agent.executor import (
    PathSandboxError,
    ToolExecutionError,
    execute_step,
    is_dangerous_tool,
)
from backend.agent.schemas import AgentEvent, EventStatus, EventType, Step
from backend.llm.client import LLMClient, LLMPlanFormatError

MAX_STEPS = 12
MAX_REPLANS = 2
ConfirmationRequester = Callable[[Step], Awaitable[bool]]


class AgentLoop:
    """Plan, confirm risky actions, execute, and replan on failures."""

    def __init__(
        self,
        llm_client: LLMClient,
        step_delay: float = 0.05,
        max_steps: int = MAX_STEPS,
        max_replans: int = MAX_REPLANS,
    ) -> None:
        self._llm_client = llm_client
        self._step_delay = max(0.0, step_delay)
        self._max_steps = max(1, min(max_steps, MAX_STEPS))
        self._max_replans = max(0, min(max_replans, MAX_REPLANS))

    async def run(
        self,
        session_id: str,
        task: str,
        confirmation_requester: ConfirmationRequester | None = None,
        context_history: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Outer safety boundary: never let an unexpected loop error escape."""

        terminal_emitted = False
        try:
            async for event in self._run_impl(
                session_id,
                task,
                confirmation_requester=confirmation_requester,
                context_history=context_history,
            ):
                if event.type in {EventType.FINAL, EventType.ERROR}:
                    terminal_emitted = True
                yield event
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not terminal_emitted:
                yield self._error_event(
                    session_id,
                    f"Agent loop 未处理异常：{exc}",
                )

    async def _run_impl(
        self,
        session_id: str,
        task: str,
        confirmation_requester: ConfirmationRequester | None = None,
        context_history: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """Execute the explicit plan-execute-observe-replan state machine."""

        history: list[dict[str, Any]] = list(context_history or [])
        history.append({"role": "user", "content": task})

        try:
            plan = await self._llm_client.generate_plan(task, history=history[:-1])
        except asyncio.CancelledError:
            raise
        except LLMPlanFormatError as exc:
            yield self._error_event(session_id, str(exc))
            return
        except Exception as exc:
            yield self._error_event(session_id, f"生成计划失败：{exc}")
            return

        if plan.is_chat:
            reply = plan.reply_content or "你好，我是 MiniWorkBuddy。"
            history.append(
                {
                    "role": "assistant",
                    "type": "chat",
                    "content": reply,
                }
            )
            yield AgentEvent(
                session_id=session_id,
                type=EventType.FINAL,
                title="MiniWorkBuddy",
                status=EventStatus.SUCCESS,
                message=reply,
                artifact={
                    "is_chat": True,
                    "reply_content": reply,
                },
            )
            return

        history.append(
            {
                "role": "assistant",
                "type": "plan",
                "content": plan.model_dump(mode="json"),
            }
        )
        yield AgentEvent(
            session_id=session_id,
            type=EventType.PLAN,
            title="执行计划已生成",
            args=plan.model_dump(mode="json"),
            status=EventStatus.SUCCESS,
            message=f"共生成 {len(plan.steps)} 个执行步骤",
        )

        if not 1 <= len(plan.steps) <= self._max_steps:
            yield self._error_event(
                session_id,
                f"计划步数必须在 1 到 {self._max_steps} 之间，实际为 {len(plan.steps)}",
            )
            return

        pending_steps = list(plan.steps)
        completed_steps: list[str] = []
        completed_ids: set[str] = set()
        artifacts: list[dict[str, Any]] = []
        execution_attempts = 0
        replan_attempts = 0

        while pending_steps:
            step = pending_steps.pop(0)
            if step.id in completed_ids:
                continue
            if execution_attempts >= self._max_steps:
                yield self._error_event(
                    session_id,
                    f"执行次数达到最大限制 {self._max_steps}",
                    step=step,
                )
                return
            execution_attempts += 1
            yield self._step_start_event(session_id, step)
            if is_dangerous_tool(step.tool):
                decision = (
                    confirmation_requester(step)
                    if confirmation_requester is not None
                    else None
                )
                yield self._need_confirm_event(session_id, step)

                approved = False
                if decision is not None:
                    try:
                        approved = bool(await decision)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        approved = False

                if not approved:
                    observation = {
                        "approved": False,
                        "error": "用户拒绝执行危险操作",
                        "step_id": step.id,
                        "tool": step.tool,
                    }
                    history.append(
                        {
                            "role": "tool",
                            "step_id": step.id,
                            "tool": step.tool,
                            "status": EventStatus.SKIPPED.value,
                            "content": observation,
                        }
                    )
                    yield AgentEvent(
                        session_id=session_id,
                        type=EventType.TOOL_RESULT,
                        step_id=step.id,
                        title=step.title,
                        tool=step.tool,
                        status=EventStatus.SKIPPED,
                        message="用户拒绝执行危险操作，任务已停止",
                        artifact=observation,
                    )
                    yield AgentEvent(
                        session_id=session_id,
                        type=EventType.FINAL,
                        title="任务已取消",
                        status=EventStatus.SKIPPED,
                        message="危险操作未获确认",
                        artifact={
                            "goal": plan.goal,
                            "completed_steps": completed_steps,
                            "artifacts": artifacts,
                            "denied_step": step.id,
                        },
                    )
                    return

            if self._step_delay:
                await asyncio.sleep(self._step_delay)

            try:
                artifact = await execute_step(step)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                traceback_text = traceback.format_exc()
                if len(traceback_text) > 8000:
                    traceback_text = "…[traceback truncated]…\n" + traceback_text[-8000:]

                if isinstance(exc, ToolExecutionError):
                    error_code = exc.code
                    error_detail = exc.detail
                elif isinstance(exc, PathSandboxError):
                    error_code = "SANDBOX_VIOLATION"
                    error_detail = {"message": str(exc)}
                else:
                    error_code = "TOOL_ERROR"
                    error_detail = {"type": type(exc).__name__}

                observation = {
                    "ok": False,
                    "error": {
                        "code": error_code,
                        "message": str(exc),
                        "detail": error_detail,
                        "exception_type": type(exc).__name__,
                        "traceback": traceback_text,
                    },
                    "step_id": step.id,
                    "tool": step.tool,
                }
                history.append(
                    {
                        "role": "tool",
                        "step_id": step.id,
                        "tool": step.tool,
                        "args": deepcopy(step.args),
                        "status": EventStatus.ERROR.value,
                        "content": observation,
                    }
                )
                yield AgentEvent(
                    session_id=session_id,
                    type=EventType.TOOL_RESULT,
                    step_id=step.id,
                    title=step.title,
                    tool=step.tool,
                    status=EventStatus.ERROR,
                    message=str(exc),
                    artifact=observation,
                )

                if replan_attempts >= self._max_replans:
                    yield self._error_event(
                        session_id,
                        f"步骤 {step.id} 连续失败，已达到最大重规划次数 {self._max_replans}",
                        step=step,
                    )
                    return

                replan_attempts += 1
                yield AgentEvent(
                    session_id=session_id,
                    type=EventType.REPLAN,
                    step_id=step.id,
                    title="自我修复",
                    tool=step.tool,
                    args=deepcopy(step.args),
                    status=EventStatus.PENDING,
                    message=(
                        "🔄 执行失败，正在自我修复中..."
                        f"（第 {replan_attempts}/{self._max_replans} 次）"
                    ),
                    artifact={
                        "attempt": replan_attempts,
                        "max_attempts": self._max_replans,
                        "failed_step": step.model_dump(mode="json"),
                        "traceback": traceback_text,
                        "observation": observation,
                    },
                )

                replan_goal = self._build_replan_goal(
                    task=task,
                    failed_step=step,
                    observation=observation,
                    traceback_text=traceback_text,
                    attempt=replan_attempts,
                    completed_steps=completed_steps,
                )
                try:
                    new_plan = await self._llm_client.generate_plan(
                        replan_goal,
                        history=history,
                    )
                except asyncio.CancelledError:
                    raise
                except LLMPlanFormatError as exc:
                    yield self._error_event(session_id, str(exc), step=step)
                    return
                except Exception as exc:
                    yield self._error_event(
                        session_id,
                        f"重新规划失败：{exc}",
                        step=step,
                    )
                    return

                history.append(
                    {
                        "role": "assistant",
                        "type": "replan",
                        "attempt": replan_attempts,
                        "content": new_plan.model_dump(mode="json"),
                    }
                )
                if not 1 <= len(new_plan.steps) <= self._max_steps:
                    yield self._error_event(
                        session_id,
                        f"重规划步数必须在 1 到 {self._max_steps} 之间",
                        step=step,
                    )
                    return

                pending_steps = [
                    candidate
                    for candidate in new_plan.steps
                    if candidate.id not in completed_ids
                ]
                if not pending_steps:
                    yield self._error_event(
                        session_id,
                        "重新规划未产生可执行的后续步骤",
                        step=step,
                    )
                    return
                continue

            completed_steps.append(step.id)
            completed_ids.add(step.id)
            artifacts.append(artifact)
            history.append(
                {
                    "role": "tool",
                    "step_id": step.id,
                    "tool": step.tool,
                    "args": deepcopy(step.args),
                    "status": EventStatus.SUCCESS.value,
                    "content": deepcopy(artifact),
                }
            )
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

    def _build_replan_goal(
        self,
        *,
        task: str,
        failed_step: Step,
        observation: dict[str, Any],
        traceback_text: str,
        attempt: int,
        completed_steps: list[str],
    ) -> str:
        failed_step_json = json.dumps(
            failed_step.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
        )
        return (
            f"原任务：{task}\n"
            "失败步骤详情：\n"
            f"{failed_step_json}\n"
            f"系统报错 Traceback：\n{traceback_text}\n"
            f"结构化 Observation：{json.dumps(observation, ensure_ascii=False)}\n"
            f"已完成步骤：{completed_steps}\n"
            f"这是第 {attempt}/{self._max_replans} 次重规划。\n"
            "请在修复错误后重新生成计划，确保不要再次犯同样的错误。\n"
            "只规划尚未完成且能修复失败的后续步骤；不要重复已成功完成的步骤。"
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
    def _need_confirm_event(session_id: str, step: Step) -> AgentEvent:
        return AgentEvent(
            session_id=session_id,
            type=EventType.NEED_CONFIRM,
            step_id=step.id,
            title=step.title,
            tool=step.tool,
            args=deepcopy(step.args),
            status=EventStatus.PENDING,
            message=f"危险操作需要确认：{step.title}",
            artifact={
                "requires_confirmation": True,
                "dangerous_tool": step.tool,
            },
        )

    @staticmethod
    def _error_event(
        session_id: str,
        message: str,
        step: Step | None = None,
    ) -> AgentEvent:
        return AgentEvent(
            session_id=session_id,
            type=EventType.ERROR,
            step_id=step.id if step else None,
            title="执行失败",
            tool=step.tool if step else None,
            status=EventStatus.ERROR,
            message=message,
        )