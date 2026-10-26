"""JSONL trace persistence and multi-turn context extraction."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.agent.schemas import AgentEvent


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SESSIONS_ROOT = (PROJECT_ROOT / "backend" / "workspace" / "sessions").resolve()
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class TracePersistenceError(RuntimeError):
    """Raised when a trace cannot be read or written."""


class SessionTrace:
    """Read and append one session's JSONL execution trace."""

    def __init__(self, session_id: str, root: Path | None = None) -> None:
        if not SESSION_ID_PATTERN.fullmatch(session_id):
            raise ValueError("Invalid session_id")
        self.session_id = session_id
        self._root = (root or SESSIONS_ROOT).resolve()
        self._session_dir = (self._root / session_id).resolve()
        if not self._session_dir.is_relative_to(self._root):
            raise ValueError("Invalid session path")
        self.path = self._session_dir / "trace.jsonl"

    @property
    def directory(self) -> Path:
        return self._session_dir

    def exists(self) -> bool:
        return self.path.is_file()

    def append_event(self, event: AgentEvent) -> None:
        self._append(event.model_dump(mode="json"))

    def append_state(self, state: str, **data: Any) -> None:
        record = {
            "record_type": "state",
            "session_id": self.session_id,
            "state": state,
            "timestamp": _utc_timestamp(),
            **data,
        }
        self._append(record)

    def _append(self, record: dict[str, Any]) -> None:
        try:
            self._session_dir.mkdir(parents=True, exist_ok=True)
            serialized = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(serialized)
                handle.write("\n")
        except OSError as exc:
            raise TracePersistenceError(
                f"无法写入 session trace：{self.session_id}"
            ) from exc

    def read_records(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            raise FileNotFoundError(self.session_id)

        records: list[dict[str, Any]] = []
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(record, dict):
                        records.append(record)
        except OSError as exc:
            raise TracePersistenceError(
                f"无法读取 session trace：{self.session_id}"
            ) from exc
        return records

    def build_context(self, max_records: int = 200) -> list[dict[str, Any]]:
        """Extract tasks, plans, tool observations, and terminal summaries."""

        if not self.exists():
            return []

        context: list[dict[str, Any]] = []
        for record in self.read_records()[-max_records:]:
            if record.get("record_type") == "state":
                state = record.get("state")
                if state == "turn_started" and record.get("task"):
                    context.append(
                        {"role": "user", "content": str(record["task"])}
                    )
                elif state == "confirmation_resolved":
                    context.append(
                        {
                            "role": "system",
                            "type": "confirmation",
                            "content": {
                                "step_id": record.get("step_id"),
                                "approved": record.get("approved"),
                            },
                        }
                    )
                continue

            event_type = record.get("type")
            if event_type == "plan":
                context.append(
                    {
                        "role": "assistant",
                        "type": "plan",
                        "content": record.get("args"),
                    }
                )
            elif event_type in {"tool_result", "replan", "final", "error"}:
                context.append(
                    {
                        "role": "tool" if event_type == "tool_result" else "assistant",
                        "type": event_type,
                        "step_id": record.get("step_id"),
                        "tool": record.get("tool"),
                        "status": record.get("status"),
                        "content": record.get("artifact") or record.get("message"),
                    }
                )
        return context