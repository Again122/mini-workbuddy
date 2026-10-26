"""FastAPI application and SSE transport for MiniWorkBuddy."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse

from backend.agent.loop import AgentLoop
from backend.agent.schemas import (
    AgentEvent,
    ConfirmRequest,
    ConfirmResponse,
    EventStatus,
    EventType,
    TaskAccepted,
    TaskRequest,
)
from backend.llm.client import LLMClient


def _format_sse(event: AgentEvent) -> str:
    payload = event.model_dump(mode="json")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"data: {data}\n\n"


@dataclass(slots=True)
class SessionState:
    session_id: str
    task: str
    events: list[AgentEvent] = field(default_factory=list)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    finished: bool = False
    worker: asyncio.Task[None] | None = None
    pending_confirmations: dict[str, asyncio.Future[bool]] = field(
        default_factory=dict
    )


class SessionManager:
    """Own session state and hand-written Agent loop background tasks."""

    def __init__(self, agent_loop: AgentLoop) -> None:
        self._agent_loop = agent_loop
        self._sessions: dict[str, SessionState] = {}

    def create_session(self, task: str) -> str:
        session_id = str(uuid.uuid4())
        state = SessionState(session_id=session_id, task=task)
        self._sessions[session_id] = state
        state.worker = asyncio.create_task(
            self._run_session(state),
            name=f"agent-session-{session_id}",
        )
        return session_id

    def get_session(self, session_id: str) -> SessionState | None:
        return self._sessions.get(session_id)

    def _request_confirmation(
        self,
        state: SessionState,
        step_id: str,
    ) -> Awaitable[bool]:
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        state.pending_confirmations[step_id] = future

        async def wait_for_decision() -> bool:
            try:
                return await future
            finally:
                state.pending_confirmations.pop(step_id, None)

        return wait_for_decision()

    def resolve_confirmation(
        self,
        session_id: str,
        step_id: str,
        approved: bool,
    ) -> bool:
        state = self.get_session(session_id)
        if state is None:
            raise KeyError("Session not found")

        future = state.pending_confirmations.get(step_id)
        if future is None or future.done():
            raise ValueError("Confirmation is not pending")

        future.set_result(approved)
        return True

    async def _run_session(self, state: SessionState) -> None:
        try:
            async for event in self._agent_loop.run(
                state.session_id,
                state.task,
                confirmation_requester=lambda step: self._request_confirmation(
                    state, step.id
                ),
            ):
                await self._publish(state, event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._publish(
                state,
                AgentEvent(
                    session_id=state.session_id,
                    type=EventType.ERROR,
                    title="执行失败",
                    status=EventStatus.ERROR,
                    message=f"Agent 执行异常：{exc}",
                ),
            )
        finally:
            await self._finish(state)

    async def _publish(self, state: SessionState, event: AgentEvent) -> None:
        async with state.condition:
            state.events.append(event)
            state.condition.notify_all()

    async def _finish(self, state: SessionState) -> None:
        for future in state.pending_confirmations.values():
            if not future.done():
                future.cancel()
        state.pending_confirmations.clear()

        async with state.condition:
            state.finished = True
            state.condition.notify_all()

    async def shutdown(self) -> None:
        workers = [
            state.worker
            for state in self._sessions.values()
            if state.worker is not None and not state.worker.done()
        ]
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)


async def _stream_session(state: SessionState) -> AsyncIterator[str]:
    """Replay retained events, then follow the session until it finishes."""

    cursor = 0
    while True:
        async with state.condition:
            while cursor >= len(state.events) and not state.finished:
                await state.condition.wait()

            pending = state.events[cursor:]
            cursor += len(pending)
            finished = state.finished

        for event in pending:
            yield _format_sse(event)

        if finished:
            return


def create_app(
    *,
    llm_client: LLMClient | None = None,
    step_delay: float = 0.05,
) -> FastAPI:
    """Create the FastAPI app with injectable dependencies for tests."""

    client = llm_client or LLMClient()
    agent_loop = AgentLoop(client, step_delay=step_delay)
    manager = SessionManager(agent_loop)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await manager.shutdown()

    app = FastAPI(
        title="MiniWorkBuddy API",
        version="0.1.0",
        lifespan=lifespan,
    )

    @app.post("/api/tasks", response_model=TaskAccepted, status_code=202)
    async def create_task(payload: TaskRequest) -> TaskAccepted:
        session_id = manager.create_session(payload.task)
        return TaskAccepted(session_id=session_id)

    @app.post(
        "/api/confirm/{session_id}/{step_id}",
        response_model=ConfirmResponse,
    )
    async def confirm_step(
        session_id: str,
        step_id: str,
        payload: ConfirmRequest,
    ) -> ConfirmResponse:
        try:
            manager.resolve_confirmation(session_id, step_id, payload.approved)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Session not found") from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=409,
                detail="Confirmation is not pending",
            ) from exc

        return ConfirmResponse(
            session_id=session_id,
            step_id=step_id,
            approved=payload.approved,
        )

    @app.get("/api/stream/{session_id}")
    async def stream_task(session_id: str) -> StreamingResponse:
        state = manager.get_session(session_id)
        if state is None:
            raise HTTPException(status_code=404, detail="Session not found")

        return StreamingResponse(
            _stream_session(state),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app


app = create_app()