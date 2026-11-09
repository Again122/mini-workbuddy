"""JSONL trace persistence and multi-turn context extraction."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.agent.schemas import AgentEvent
from backend.paths import workspace_root


SESSIONS_ROOT = (workspace_root() / "sessions").resolve()
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


_HISTORY_PATH_KEYS = {
    "path",
    "file_path",
    "output_path",
    "report_path",
    "chart_path",
    "zip_path",
    "bundle_zip",
    "bundle_path",
    "download_path",
}
_HISTORY_VALUE_KEYS = (
    "row_count",
    "sample_rows",
    "rows",
    "rows_before",
    "rows_after",
    "file_count",
    "count",
    "language",
    "bytes_written",
    "charts_count",
    "mime",
)


def _compact_text(value: Any, limit: int = 220) -> str:
    text = str(value or "").strip().replace("\n", " ")
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _collect_paths(value: Any, *, depth: int = 0) -> list[str]:
    if depth > 4:
        return []
    paths: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _HISTORY_PATH_KEYS and isinstance(item, str) and item.strip():
                paths.append(item.strip())
            elif key in {"artifact", "artifacts", "data"}:
                paths.extend(_collect_paths(item, depth=depth + 1))
    elif isinstance(value, list):
        for item in value[:12]:
            paths.extend(_collect_paths(item, depth=depth + 1))
    return paths


def _summarize_tool_result(record: dict[str, Any]) -> str:
    tool = str(record.get("tool") or "tool")
    status = str(record.get("status") or "unknown")
    artifact = record.get("artifact")
    if not isinstance(artifact, dict):
        return f"{tool} {status}: {_compact_text(record.get('message'))}"

    error = artifact.get("error")
    if isinstance(error, dict):
        reason = error.get("message") or error.get("code") or "未知错误"
        return f"{tool} 失败: {_compact_text(reason)}"

    data = artifact.get("data") if isinstance(artifact.get("data"), dict) else artifact
    details: list[str] = []
    for key in _HISTORY_VALUE_KEYS:
        value = data.get(key)
        if value not in (None, "", [], {}):
            details.append(f"{key}={_compact_text(value, 80)}")

    columns = data.get("columns")
    if isinstance(columns, list) and columns:
        details.append(f"columns={_compact_text(', '.join(map(str, columns[:12])), 160)}")

    highlights = data.get("highlights")
    if isinstance(highlights, list) and highlights:
        details.append(f"highlights={_compact_text(' | '.join(map(str, highlights[:2])), 220)}")

    paths = _collect_paths(artifact)
    if paths:
        details.append(f"paths={', '.join(dict.fromkeys(paths))[:240]}")

    if not details:
        details.append(_compact_text(record.get("message") or "执行完成"))
    return f"{tool} {status}: " + "; ".join(details)


def _final_conclusion(record: dict[str, Any]) -> str:
    artifact = record.get("artifact")
    if isinstance(artifact, dict):
        for key in ("conclusion", "summary", "narrative"):
            value = artifact.get(key)
            if isinstance(value, str) and value.strip():
                return _compact_text(value, 500)
        data = artifact.get("data")
        if isinstance(data, dict):
            for key in ("conclusion", "summary", "narrative"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    return _compact_text(value, 500)
    return _compact_text(record.get("message") or "未提供最终结论", 500)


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

    def build_context(self, max_records: int | None = None) -> list[dict[str, Any]]:
        """Build compact state summaries while preserving goals and conclusions."""

        if not self.exists():
            return []

        records = self.read_records()
        if max_records is not None and max_records > 0:
            records = records[-max_records:]

        context: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None

        def start_turn(task: str = "") -> dict[str, Any]:
            return {
                "task": task,
                "goal": "",
                "trajectory": [],
                "outputs": [],
                "final_conclusion": "",
                "terminal_message": "",
            }

        def flush_turn(turn: dict[str, Any] | None) -> None:
            if not turn:
                return
            task = _compact_text(turn.get("task"), 500)
            goal = _compact_text(turn.get("goal") or turn.get("task"), 500)
            if not task and not goal and not turn.get("trajectory"):
                return

            trajectory = turn.get("trajectory") or ["无工具执行记录"]
            if len(trajectory) > 20:
                omitted = len(trajectory) - 20
                trajectory = trajectory[-20:]
                trajectory.insert(0, f"更早的 {omitted} 条执行记录已合并省略")

            outputs = list(dict.fromkeys(turn.get("outputs") or []))
            conclusion = turn.get("final_conclusion") or turn.get("terminal_message")
            summary_lines = [
                f"历史任务目标：{goal}",
                "历史执行轨迹：" + " → ".join(trajectory),
            ]
            if conclusion:
                summary_lines.append(f"历史最终结论：{_compact_text(conclusion, 700)}")
            if outputs:
                summary_lines.append(
                    "可复用文件：" + ", ".join(outputs[:12])
                    + "。需要原始细节时按路径调用 read_csv 或 read_text，不要凭记忆猜测。"
                )
            if task:
                context.append({"role": "user", "content": task})
            context.append(
                {
                    "role": "assistant",
                    "type": "turn_summary",
                    "content": "\n".join(summary_lines),
                }
            )

        for record in records:
            if record.get("record_type") == "state":
                state = record.get("state")
                if state == "turn_started":
                    flush_turn(current)
                    current = start_turn(str(record.get("task") or ""))
                elif current is None:
                    current = start_turn()
                if state == "confirmation_resolved":
                    decision = "同意" if record.get("approved") else "拒绝"
                    current["trajectory"].append(
                        f"用户{decision}执行步骤 {record.get('step_id') or ''}".strip()
                    )
                continue

            if current is None:
                current = start_turn()

            event_type = record.get("type")
            if event_type == "plan":
                plan = record.get("args")
                if isinstance(plan, dict):
                    current["goal"] = str(plan.get("goal") or current.get("goal") or "")
            elif event_type == "tool_result":
                current["trajectory"].append(_summarize_tool_result(record))
                current["outputs"].extend(_collect_paths(record.get("artifact")))
            elif event_type == "replan":
                current["trajectory"].append(
                    f"replan: {_compact_text(record.get('message') or '重新规划', 180)}"
                )
            elif event_type in {"final", "error"}:
                current["final_conclusion"] = _final_conclusion(record)
                current["terminal_message"] = str(record.get("message") or "")
                current["outputs"].extend(_collect_paths(record.get("artifact")))

        flush_turn(current)
        return context
