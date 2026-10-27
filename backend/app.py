"""FastAPI application and SSE transport for MiniWorkBuddy."""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import uuid
from collections.abc import AsyncIterator, Awaitable
from pathlib import Path
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend.agent.loop import AgentLoop
from backend.agent.memory import SESSIONS_ROOT, SessionTrace, TracePersistenceError
from backend.agent.schemas import (
    AgentEvent,
    ConfirmRequest,
    ConfirmResponse,
    EventStatus,
    EventType,
    SessionHistoryResponse,
    TaskAccepted,
    TaskRequest,
)
from backend.llm.client import LLMClient


logger = logging.getLogger("miniworkbuddy.api")
WORKSPACE_ROOT = SESSIONS_ROOT.parent
OUTPUT_ROOT = (WORKSPACE_ROOT / "output").resolve()
FRONTEND_DIR = (Path(__file__).resolve().parents[1] / "frontend").resolve()


def _resolve_artifact_file(session_id: str, filename: str) -> Path:
    """Locate an artifact inside the session directory or shared output root."""

    try:
        trace = SessionTrace(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Session not found") from exc
    if not trace.exists():
        raise HTTPException(status_code=404, detail="Session not found")

    if not filename or "\x00" in filename or ":" in filename:
        raise HTTPException(status_code=400, detail="Invalid artifact path")

    relative = Path(filename)
    if relative.is_absolute() or relative.drive or ".." in relative.parts:
        raise HTTPException(status_code=400, detail="Invalid artifact path")

    candidate_roots = (
        trace.directory,
        OUTPUT_ROOT / session_id,
        OUTPUT_ROOT,
    )
    for root in candidate_roots:
        resolved_root = root.resolve(strict=False)
        candidate = (resolved_root / relative).resolve(strict=False)
        if not candidate.is_relative_to(resolved_root):
            raise HTTPException(status_code=400, detail="Invalid artifact path")
        if candidate.is_file():
            return candidate

    raise HTTPException(status_code=404, detail="Artifact not found")


def _artifact_response(path: Path, *, attachment: bool) -> FileResponse:
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    disposition = "attachment" if attachment else "inline"
    return FileResponse(
        path,
        media_type=media_type,
        filename=path.name,
        content_disposition_type=disposition,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _format_sse(event: AgentEvent) -> str:
    payload = event.model_dump(mode="json")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"data: {data}\n\n"


@dataclass(slots=True)
class SessionState:
    session_id: str
    task: str
    trace: SessionTrace
    agent_loop: AgentLoop
    events: list[AgentEvent] = field(default_factory=list)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    finished: bool = False
    worker: asyncio.Task[None] | None = None
    pending_confirmations: dict[str, asyncio.Future[bool]] = field(
        default_factory=dict
    )


class SessionBusyError(RuntimeError):
    """Raised when a second turn starts before the current turn ends."""


class SessionManager:
    """Own session state and hand-written Agent loop background tasks."""

    def __init__(self, agent_loop: AgentLoop) -> None:
        self._agent_loop = agent_loop
        self._sessions: dict[str, SessionState] = {}

    def create_session(
        self,
        task: str,
        session_id: str | None = None,
        agent_loop: AgentLoop | None = None,
    ) -> str:
        selected_loop = agent_loop or self._agent_loop
        if session_id is None:
            session_id = str(uuid.uuid4())
            trace = SessionTrace(session_id)
            state = SessionState(
                session_id=session_id,
                task=task,
                trace=trace,
                agent_loop=selected_loop,
            )
            self._sessions[session_id] = state
        else:
            trace = SessionTrace(session_id)
            if not trace.exists():
                raise KeyError("Session not found")

            state = self._sessions.get(session_id)
            if state is not None and state.worker and not state.worker.done():
                raise SessionBusyError("Session is already running")

            if state is None:
                state = SessionState(
                    session_id=session_id,
                    task=task,
                    trace=trace,
                    agent_loop=selected_loop,
                )
                self._sessions[session_id] = state
            else:
                state.task = task
                state.agent_loop = selected_loop
                state.events.clear()
                state.finished = False
                state.pending_confirmations.clear()
                state.worker = None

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
        message: str | None = None,
    ) -> bool:
        state = self.get_session(session_id)
        if state is None:
            raise KeyError("Session not found")

        future = state.pending_confirmations.get(step_id)
        if future is None or future.done():
            raise ValueError("Confirmation is not pending")

        state.trace.append_state(
            "confirmation_resolved",
            step_id=step_id,
            approved=approved,
            message=message,
        )
        future.set_result(approved)
        return True

    async def _run_session(self, state: SessionState) -> None:
        terminal_status = "incomplete"
        try:
            previous_context = state.trace.build_context()
            state.trace.append_state("turn_started", task=state.task)

            async for event in state.agent_loop.run(
                state.session_id,
                state.task,
                confirmation_requester=lambda step: self._request_confirmation(
                    state, step.id
                ),
                context_history=previous_context,
            ):
                if event.type in {EventType.FINAL, EventType.ERROR}:
                    terminal_status = event.status.value if event.status else "error"
                await self._publish(state, event)
        except asyncio.CancelledError:
            terminal_status = "cancelled"
            raise
        except Exception as exc:
            terminal_status = "error"
            error_event = AgentEvent(
                session_id=state.session_id,
                type=EventType.ERROR,
                title="执行失败",
                status=EventStatus.ERROR,
                message=f"Agent 执行异常：{exc}",
            )
            try:
                await self._publish(state, error_event)
            except TracePersistenceError:
                await self._append_event(state, error_event)
        finally:
            try:
                state.trace.append_state(
                    "turn_finished",
                    status=terminal_status,
                    event_count=len(state.events),
                )
            except TracePersistenceError:
                pass
            await self._finish(state)

    async def _publish(self, state: SessionState, event: AgentEvent) -> None:
        state.trace.append_event(event)
        await self._append_event(state, event)

    async def _append_event(self, state: SessionState, event: AgentEvent) -> None:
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

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        logger.error(
            "Unhandled API exception on %s",
            request.url.path,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "type": "internal_error",
                    "message": "Internal server error",
                    "path": request.url.path,
                }
            },
        )

    @app.post("/api/tasks", response_model=TaskAccepted, status_code=202)
    async def create_task(payload: TaskRequest) -> TaskAccepted:
        turn_loop: AgentLoop | None = None
        byok_requested = any(
            value not in (None, "")
            for value in (
                payload.provider,
                payload.api_key,
                payload.base_url,
                payload.model_name,
            )
        )
        if byok_requested:
            try:
                turn_client = LLMClient(
                    provider=payload.provider,
                    api_key=payload.api_key,
                    base_url=payload.base_url,
                    model_name=payload.model_name,
                )
                turn_loop = AgentLoop(turn_client, step_delay=step_delay)
            except (ValueError, RuntimeError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            session_id = manager.create_session(
                payload.task,
                session_id=payload.session_id,
                agent_loop=turn_loop,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Session not found") from exc
        except SessionBusyError as exc:
            raise HTTPException(
                status_code=409,
                detail="Session is already running",
            ) from exc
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
            manager.resolve_confirmation(
                session_id,
                step_id,
                payload.approved,
                message=payload.message,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Session not found") from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=409,
                detail="Confirmation is not pending",
            ) from exc
        except TracePersistenceError as exc:
            raise HTTPException(
                status_code=500,
                detail="Failed to persist confirmation",
            ) from exc

        return ConfirmResponse(
            session_id=session_id,
            step_id=step_id,
            approved=payload.approved,
        )

    @app.get(
        "/api/sessions/{session_id}",
        response_model=SessionHistoryResponse,
    )
    async def get_session_history(session_id: str) -> SessionHistoryResponse:
        try:
            trace = SessionTrace(session_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Session not found") from exc

        if not trace.exists():
            raise HTTPException(status_code=404, detail="Session not found")
        try:
            records = trace.read_records()
        except TracePersistenceError as exc:
            raise HTTPException(
                status_code=500,
                detail="Failed to read session trace",
            ) from exc

        return SessionHistoryResponse(session_id=session_id, records=records)

    @app.get("/api/artifacts/{session_id}/{filename:path}")
    async def preview_artifact(session_id: str, filename: str) -> FileResponse:
        artifact = _resolve_artifact_file(session_id, filename)
        return _artifact_response(artifact, attachment=False)

    @app.get("/api/download/{session_id}/{filename:path}")
    async def download_artifact(session_id: str, filename: str) -> FileResponse:
        artifact = _resolve_artifact_file(session_id, filename)
        return _artifact_response(artifact, attachment=True)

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

    if FRONTEND_DIR.is_dir():
        # Mount last so /api, /docs and /openapi.json keep priority.
        app.mount(
            "/",
            StaticFiles(directory=str(FRONTEND_DIR), html=True),
            name="frontend",
        )

    return app


app = create_app()
