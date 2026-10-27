"""Pydantic models shared by the MiniWorkBuddy API and Agent loop."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""

    return datetime.now(timezone.utc)


class EventType(str, Enum):
    """Event kinds emitted over SSE."""

    PLAN = "plan"
    STEP_START = "step_start"
    TOOL_RESULT = "tool_result"
    NEED_CONFIRM = "need_confirm"
    REPLAN = "replan"
    FINAL = "final"
    ERROR = "error"


class EventStatus(str, Enum):
    """Lifecycle state carried by an agent event."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    ERROR = "error"
    SKIPPED = "skipped"


class TaskRequest(BaseModel):
    """Request body for POST /api/tasks."""

    model_config = ConfigDict(extra="forbid")

    task: str = Field(min_length=1)
    session_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_-]+$",
    )
    provider: str | None = Field(default=None, max_length=64)
    api_key: str | None = Field(default=None, max_length=4096, repr=False)
    base_url: str | None = Field(default=None, max_length=2048)
    model_name: str | None = Field(default=None, max_length=256)

    @field_validator("task")
    @classmethod
    def task_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("task must not be blank")
        return value


class TaskAccepted(BaseModel):
    """Response body returned after a task session is created."""

    session_id: str
    status: Literal["accepted"] = "accepted"


class SessionHistoryResponse(BaseModel):
    """Complete persisted trace for one session."""

    session_id: str
    records: list[dict[str, Any]]


class ConfirmRequest(BaseModel):
    """Request body for resolving a pending dangerous tool step."""

    model_config = ConfigDict(extra="forbid")

    approved: bool
    message: str | None = Field(default=None, max_length=1000)


class ConfirmResponse(BaseModel):
    """Result returned after a confirmation decision is accepted."""

    session_id: str
    step_id: str
    approved: bool
    status: Literal["resolved"] = "resolved"


class Step(BaseModel):
    """One executable step in an agent plan."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    args: dict[str, Any]
    reason: str = Field(min_length=1)


class Plan(BaseModel):
    """Structured task plan or conversational reply returned by the LLM."""

    model_config = ConfigDict(extra="forbid")

    goal: str = Field(default="")
    steps: list[Step] = Field(default_factory=list)
    is_chat: bool = False
    reply_content: str | None = None

    @model_validator(mode="after")
    def validate_plan_kind(self) -> "Plan":
        if self.is_chat:
            if not self.reply_content or not self.reply_content.strip():
                raise ValueError("chat responses require reply_content")
            if self.steps:
                raise ValueError("chat responses must not contain steps")
            return self

        if not self.goal.strip():
            raise ValueError("task plans require a non-empty goal")

        step_ids = [step.id for step in self.steps]
        if len(step_ids) != len(set(step_ids)):
            raise ValueError("step ids must be unique")
        return self


class AgentEvent(BaseModel):
    """A single SSE data payload.

    All fields are intentionally serialized, including None values. This keeps
    the wire format aligned with docs/contract.md.
    """

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1)
    type: EventType
    step_id: str | None = None
    title: str | None = None
    tool: str | None = None
    args: dict[str, Any] | None = None
    status: EventStatus | None = None
    message: str | None = None
    artifact: dict[str, Any] | None = None
    timestamp: datetime = Field(default_factory=utc_now)