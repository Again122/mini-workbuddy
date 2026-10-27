"""产物日志（artifact journal）。

## 为什么需要它

A 的 `AgentLoop.execute_step()` 原样透传 `step.args`，**不会**把
`input_step: "step-1"` 解析成真实文件路径。而 A 的 Mock 计划恰好大量使用
这种引用形式：

    step-2  clean_data     {"input_step": "step-1", ...}
    step-4  make_chart     {"input_step": "step-3", ...}
    step-5  render_report  {"input_steps": ["step-3", "step-4"], ...}

工具函数签名里也拿不到自己属于哪个 step，所以无法直接把 step id 映射成路径。

解决办法：每次工具产出文件后，往 `workspace/output/.artifact_journal.jsonl`
追加一行记录。下游工具拿到 `input_step` 时，用「最近一次产出的同类文件」
来解析。因为流水线是按 step 顺序执行的，最近一条记录就是上游产物。

## 设计原则

1. **best-effort**：日志读写失败绝不能影响工具主流程，一律静默忽略
2. 只记录相对 workspace 的 POSIX 路径，避免绝对路径泄漏
3. 滚动保留最近 `MAX_ENTRIES` 条，防止无限增长
4. 并发安全用简单的「读-改-写全量覆盖」，本项目规模足够

## 已知边界

多会话并发时共享同一份日志，理论上可能串台。当前阶段接受该限制，
后续可由 A 在 `execute_step` 里注入 step_id 彻底解决。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .sandbox import WORKSPACE_ROOT, to_workspace_relative

JOURNAL_PATH = WORKSPACE_ROOT / "output" / ".artifact_journal.jsonl"
MAX_ENTRIES = 200


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def record(
    tool: str,
    *,
    outputs: list[Path | str] | None = None,
    inputs: list[Path | str] | None = None,
    kind: str | None = None,
    note: str = "",
) -> None:
    """追加一条产物记录。任何异常都被吞掉。"""

    def _norm(items: list[Path | str] | None) -> list[str]:
        result = []
        for item in items or []:
            if item is None:
                continue
            path = item if isinstance(item, Path) else Path(str(item))
            result.append(to_workspace_relative(path))
        return result

    entry = {
        "id": uuid.uuid4().hex[:12],
        "tool": tool,
        "kind": kind or tool,
        "outputs": _norm(outputs),
        "inputs": _norm(inputs),
        "note": note,
        "timestamp": _now(),
    }

    try:
        JOURNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
        with JOURNAL_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        _trim()
    except Exception:
        # 日志是尽力而为的旁路能力，失败不影响工具本身
        pass


def _trim() -> None:
    """保留最近 MAX_ENTRIES 条记录。"""
    try:
        if not JOURNAL_PATH.is_file():
            return
        lines = JOURNAL_PATH.read_text(encoding="utf-8").splitlines()
        lines = [ln for ln in lines if ln.strip()]
        if len(lines) <= MAX_ENTRIES:
            return
        kept = lines[-MAX_ENTRIES:]
        tmp = JOURNAL_PATH.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
        tmp.replace(JOURNAL_PATH)
    except Exception:
        pass


def read_entries() -> list[dict[str, Any]]:
    """返回全部日志条目（按时间从旧到新）。失败返回空列表。"""
    try:
        if not JOURNAL_PATH.is_file():
            return []
        entries = []
        for line in JOURNAL_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries
    except Exception:
        return []


def _matching_files(entry: dict, suffix: str | None) -> list[str]:
    """取一条记录里匹配后缀的文件，outputs 优先于 inputs。"""
    if suffix is None:
        return list(entry.get("outputs") or []) + list(entry.get("inputs") or [])

    lowered = suffix.lower()
    outputs = [o for o in entry.get("outputs") or [] if o.lower().endswith(lowered)]
    inputs = [i for i in entry.get("inputs") or [] if i.lower().endswith(lowered)]
    return outputs or inputs


def latest(*, suffix: str | None = None, tool: str | None = None) -> dict | None:
    """返回最近一条符合条件的记录。

    Args:
        suffix: 只考虑带该后缀的文件，如 ".csv"；outputs 优先，其次 inputs
        tool: 只考虑该工具产出的记录

    同时看 inputs 是必需的：read_csv 只读取不产出，但下游 clean_data
    需要通过 `input_step: "step-1"` 找到它读过的那个文件。
    """
    entries = read_entries()
    for entry in reversed(entries):
        if tool is not None and entry.get("tool") != tool:
            continue
        if not _matching_files(entry, suffix):
            continue
        return entry
    return None


def latest_file(*, suffix: str = ".csv", tool: str | None = None) -> str:
    """返回最近涉及（产出或消费）的、带指定后缀的文件路径。找不到返回 ''。"""
    entry = latest(suffix=suffix, tool=tool)
    if entry is None:
        return ""
    files = _matching_files(entry, suffix)
    return files[-1] if files else ""


def recent(limit: int = 10, *, suffix: str | None = None) -> list[dict]:
    """返回最近的若干条记录（按时间从新到旧）。"""
    entries = read_entries()
    if suffix is not None:
        entries = [e for e in entries if _matching_files(e, suffix)]
    return list(reversed(entries))[:limit]


def resolve_input(
    explicit: str | None,
    input_step: str | list[str] | None = None,
    *,
    suffix: str = ".csv",
    tool: str | None = None,
) -> tuple[str, str, str | None]:
    """解析输入文件，返回 (path, source, journal_id)。

    解析优先级：

    1. `explicit` 非空 → 直接用，source="explicit"
    2. `input_step` 非空 → 查日志最近一条带该后缀的产出，source="journal"
    3. 都不行 → 扫描 workspace（output/ 优先、按 mtime 取最新；
       再退回 data/sales.csv），source="auto"

    source 会写进工具返回值，便于排查「这一步到底读了哪个文件」。
    解析失败返回 ("", "unresolved", None)。
    """
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip(), "explicit", None

    if input_step:
        entry = latest(suffix=suffix, tool=tool)
        if entry is not None:
            files = _matching_files(entry, suffix)
            if files:
                return files[-1], "journal", entry.get("id")

    return _scan_workspace(suffix), "auto", None


def _scan_workspace(suffix: str) -> str:
    """扫描 workspace 找最新的匹配文件。output/ 优先于 data/。"""
    try:
        candidates: list[tuple[float, Path]] = []

        output_dir = WORKSPACE_ROOT / "output"
        if output_dir.is_dir():
            for item in output_dir.rglob("*" + suffix):
                if item.is_file():
                    candidates.append((item.stat().st_mtime, item))

        if candidates:
            candidates.sort(key=lambda pair: pair[0], reverse=True)
            return to_workspace_relative(candidates[0][1])

        preferred = WORKSPACE_ROOT / "data" / ("sales" + suffix)
        if preferred.is_file():
            return to_workspace_relative(preferred)

        for item in sorted(WORKSPACE_ROOT.rglob("*" + suffix)):
            if item.is_file():
                return to_workspace_relative(item)
    except Exception:
        pass

    return ""


def clear() -> None:
    """清空日志，仅供测试使用。"""
    try:
        if JOURNAL_PATH.exists():
            JOURNAL_PATH.unlink()
    except Exception:
        pass
