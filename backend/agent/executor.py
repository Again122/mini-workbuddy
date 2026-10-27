"""Sandboxed tool execution boundary for the hand-written Agent loop."""

from __future__ import annotations

import importlib
import inspect
from collections.abc import Callable, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic_core import to_jsonable_python

from backend.agent.schemas import Step


PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = (PROJECT_ROOT / "backend" / "workspace").resolve()

DANGEROUS_TOOLS = frozenset(
    {
        "write_file",
        "delete_file",
        "move_file",
        "execute_shell",
        "run_command",
    }
)

_PATH_KEYS = {
    "path",
    "paths",
    "file",
    "files",
    "filename",
    "source",
    "sources",
    "destination",
    "destinations",
    "output",
    "input",
    "target",
    "targets",
}


class ToolExecutionError(RuntimeError):
    """Raised when a tool cannot be resolved or executed."""

    def __init__(
        self,
        tool: str,
        message: str,
        *,
        code: str = "TOOL_ERROR",
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.tool = tool
        self.code = code
        self.detail = detail or {}
        super().__init__(f"工具 {tool} 执行失败：{message}")


class ToolNotFoundError(ToolExecutionError):
    """Raised when a plan references an unavailable tool."""

    def __init__(self, tool: str, message: str) -> None:
        super().__init__(tool, message, code="TOOL_NOT_FOUND")


class PathSandboxError(ValueError):
    """Raised when a tool argument attempts to escape backend/workspace."""


def is_dangerous_tool(tool_name: str) -> bool:
    """Return whether a tool must wait for explicit user confirmation."""

    if tool_name in DANGEROUS_TOOLS:
        return True

    registry = _load_registry_module()
    if registry is None:
        return False

    getter = getattr(registry, "get_tool_meta", None)
    if not callable(getter):
        return False
    try:
        metadata = getter(tool_name)
    except Exception:
        return False
    return bool(isinstance(metadata, dict) and metadata.get("dangerous"))


def resolve_workspace_path(raw_path: str) -> Path:
    """Resolve a workspace-relative path and reject absolute/traversal paths."""

    if not isinstance(raw_path, str) or not raw_path.strip():
        raise PathSandboxError("文件路径必须是非空字符串")

    candidate = Path(raw_path.strip())
    if candidate.is_absolute() or candidate.drive:
        raise PathSandboxError(f"禁止使用绝对路径：{raw_path}")
    if ".." in candidate.parts:
        raise PathSandboxError(f"禁止路径穿越：{raw_path}")

    resolved = (WORKSPACE_ROOT / candidate).resolve(strict=False)
    if not resolved.is_relative_to(WORKSPACE_ROOT):
        raise PathSandboxError(f"路径超出 workspace：{raw_path}")
    return resolved


def _is_path_key(key: str) -> bool:
    normalized = key.strip().lower()
    if normalized in _PATH_KEYS:
        return True
    return normalized.endswith(
        ("_path", "_paths", "_file", "_files", "_dir", "_directory")
    )


def _validate_path_argument(key: str, value: Any) -> None:
    if isinstance(value, Mapping):
        for nested_key, nested_value in value.items():
            _validate_path_argument(str(nested_key), nested_value)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _validate_path_argument(key, item)
        return
    if isinstance(value, str) and _is_path_key(key):
        resolve_workspace_path(value)


def validate_step_args(args: dict[str, Any]) -> dict[str, Any]:
    """Validate all path-like args and return a defensive copy for execution."""

    for key, value in args.items():
        _validate_path_argument(key, value)
    return deepcopy(args)


def _mock_read_csv(path: str = "data/sales.csv", **_: Any) -> dict[str, Any]:
    return {
        "path": path,
        "rows": 120,
        "columns": ["date", "region", "sales"],
        "mock": True,
    }


def _mock_clean_data(**_: Any) -> dict[str, Any]:
    return {
        "rows_before": 120,
        "rows_after": 118,
        "dropped_rows": 2,
        "duplicates_removed": 1,
        "mock": True,
    }


def _mock_compute_stats(
    group_by: str = "region",
    metric: str = "sales",
    **_: Any,
) -> dict[str, Any]:
    return {
        "group_by": group_by,
        "metric": metric,
        "total": 82350.0,
        "top_region": "华东",
        "mock": True,
    }


def _mock_make_chart(
    chart_type: str = "bar",
    **_: Any,
) -> dict[str, Any]:
    return {
        "chart_type": chart_type,
        "path": "artifacts/sales_by_region.png",
        "series_count": 5,
        "mock": True,
    }


def _mock_render_report(
    format: str = "markdown",
    **_: Any,
) -> dict[str, Any]:
    return {
        "format": format,
        "path": "artifacts/sales_report.md",
        "mock": True,
    }


def _mock_write_file(
    path: str,
    content: str = "",
    **_: Any,
) -> dict[str, Any]:
    target = resolve_workspace_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {
        "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
        "bytes": len(content.encode("utf-8")),
        "mock": True,
    }


# Fallback implementations only. Registry tools always take precedence in _resolve_tool.
MOCK_TOOLS: dict[str, Callable[..., Any]] = {
    "read_csv": _mock_read_csv,
    "clean_data": _mock_clean_data,
    "compute_stats": _mock_compute_stats,
    "make_chart": _mock_make_chart,
    "render_report": _mock_render_report,
    "write_file": _mock_write_file,
}

def _load_registry_module() -> Any | None:
    """Import B's registry, returning None only when it is not installed yet."""

    try:
        return importlib.import_module("backend.tools.registry")
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        if missing in {"backend.tools", "backend.tools.registry"}:
            return None
        raise


def _registry_tool(registry: Any, tool_name: str) -> Callable[..., Any] | None:
    getter = getattr(registry, "get_tool", None)
    if callable(getter):
        try:
            candidate = getter(tool_name)
        except (KeyError, LookupError):
            candidate = None
        if callable(candidate):
            return candidate

    for collection_name in ("TOOLS", "REGISTRY"):
        collection = getattr(registry, collection_name, None)
        if isinstance(collection, Mapping):
            candidate = collection.get(tool_name)
            if callable(candidate):
                return candidate

    candidate = getattr(registry, tool_name, None)
    return candidate if callable(candidate) else None


def _resolve_tool(tool_name: str) -> Callable[..., Any]:
    registry = _load_registry_module()
    if registry is not None:
        real_tool = _registry_tool(registry, tool_name)
        if real_tool is not None:
            return real_tool

    fallback_tool = MOCK_TOOLS.get(tool_name)
    if fallback_tool is not None:
        return fallback_tool

    raise ToolNotFoundError(
        tool_name,
        "真实工具注册表和本地 Mock 均未提供该工具",
    )


def _normalize_artifact(result: Any) -> dict[str, Any]:
    """Convert arbitrary tool output into the JSON object required by SSE."""

    if isinstance(result, BaseModel):
        result = result.model_dump(mode="json")
    payload = to_jsonable_python(result)
    if isinstance(payload, dict):
        return payload
    return {"result": payload}


async def execute_step(step: Step) -> dict[str, Any]:
    """Validate path arguments, resolve one tool, and execute it safely."""

    safe_args = validate_step_args(step.args)
    tool = _resolve_tool(step.tool)

    try:
        result = tool(**safe_args)
        if inspect.isawaitable(result):
            result = await result
    except PathSandboxError:
        raise
    except Exception as exc:
        raise ToolExecutionError(
            step.tool,
            str(exc),
            code=getattr(exc, "code", "TOOL_ERROR"),
            detail=getattr(exc, "detail", {}),
        ) from exc

    artifact = _normalize_artifact(result)
    if artifact.get("ok") is False:
        error = artifact.get("error")
        if not isinstance(error, dict):
            error = {}
        raise ToolExecutionError(
            step.tool,
            str(error.get("message") or "工具返回失败"),
            code=str(error.get("code") or "TOOL_ERROR"),
            detail=error.get("detail") if isinstance(error.get("detail"), dict) else {},
        )
    return artifact
