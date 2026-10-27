"""基础文件工具：list_files / read_csv / read_text / write_file。

约定：
1. 所有路径必须经 sandbox 校验，越界抛 SandboxViolation
2. 所有异常由 errors.guard 捕获，返回统一结构
   {"ok": True, "data": ...} / {"ok": False, "error": {...}}
3. write_file 标记 dangerous=True，供内核接入二次确认
"""

from __future__ import annotations

import csv
from datetime import datetime

from .csv_utils import read_rows
from .errors import ToolInputError, error_result, guard
from .journal import record as journal_record
from .registry import register_tool
from .sandbox import (
    MAX_READ_BYTES,
    check_write_size,
    resolve,
    resolve_for_write,
    to_workspace_relative,
)

MAX_PREVIEW_ROWS = 50
MAX_TEXT_CHARS = 200_000
DEFAULT_TEXT_CHARS = 20_000


@register_tool(
    "list_files",
    description="列出指定目录下的文件与子目录，支持递归与通配符过滤。",
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "目录路径，相对 workspace 根目录，默认 '.'",
                "default": ".",
            },
            "recursive": {"type": "boolean", "description": "是否递归子目录，默认 false", "default": False},
            "pattern": {"type": "string", "description": "glob 过滤，如 '*.csv'，默认 '*'", "default": "*"},
            "include_dirs": {"type": "boolean", "description": "是否包含目录条目，默认 false", "default": False},
            "limit": {"type": "integer", "description": "最大返回条目数，1-5000，默认 500", "default": 500, "minimum": 1, "maximum": 5000},
        },
        "required": [],
    },
)
@guard
def list_files(
    path: str = ".",
    recursive: bool = False,
    pattern: str = "*",
    include_dirs: bool = False,
    limit: int = 500,
) -> dict:
    if not isinstance(limit, int) or not 1 <= limit <= 5000:
        return error_result("INVALID_ARGS", "limit 必须是 1-5000 的整数", {"limit": limit})
    if not isinstance(recursive, bool):
        return error_result("INVALID_ARGS", "recursive 必须是布尔值", {"recursive": recursive})

    target = resolve(path)

    if not target.is_dir():
        return error_result("NOT_A_DIRECTORY", f"目标不是目录：{path}", {"path": path})

    iterator = target.rglob(pattern) if recursive else target.glob(pattern)

    entries: list[dict] = []
    truncated = False
    for item in iterator:
        if len(entries) >= limit:
            truncated = True
            break
        try:
            is_dir = item.is_dir()
        except OSError:
            continue
        if is_dir and not include_dirs:
            continue
        try:
            stat = item.stat()
        except OSError:
            continue
        entries.append(
            {
                "name": item.name,
                "path": to_workspace_relative(item),
                "type": "dir" if is_dir else "file",
                "size": None if is_dir else stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
            }
        )

    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))

    return {
        "ok": True,
        "data": {
            "path": to_workspace_relative(target),
            "entries": entries,
            "count": len(entries),
            "truncated": truncated,
        },
    }


@register_tool(
    "read_csv",
    description="读取 CSV 文件，返回列名、行数与前若干行摘要（不返回全量数据）。",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "CSV 路径，相对 workspace 根目录"},
            "preview_rows": {"type": "integer", "description": "预览行数，1-50，默认 5", "default": 5, "minimum": 1, "maximum": 50},
            "encoding": {"type": "string", "description": "文件编码，默认 utf-8", "default": "utf-8"},
            "delimiter": {"type": "string", "description": "分隔符，默认 ','", "default": ","},
        },
        "required": ["path"],
    },
)
@guard
def read_csv(
    path: str,
    preview_rows: int = 5,
    encoding: str = "utf-8",
    delimiter: str = ",",
) -> dict:
    if not isinstance(preview_rows, int) or not 1 <= preview_rows <= MAX_PREVIEW_ROWS:
        return error_result(
            "INVALID_ARGS", f"preview_rows 必须是 1-{MAX_PREVIEW_ROWS} 的整数", {"preview_rows": preview_rows}
        )

    target, columns, rows, ragged = read_rows(path, encoding=encoding, delimiter=delimiter)

    preview = [[row.get(col, "") for col in columns] for row in rows[:preview_rows]]

    # read_csv 不产出文件，但仍要登记输入：下游 clean_data / compute_stats
    # 常用 `input_step: "step-1"` 引用它读过的那个 CSV。
    journal_record("read_csv", outputs=[], inputs=[target], note=f"rows={len(rows)}")

    return {
        "ok": True,
        "data": {
            "path": to_workspace_relative(target),
            "encoding": encoding,
            "delimiter": delimiter,
            "columns": columns,
            "row_count": len(rows),
            "preview": preview,
            "file_size": target.stat().st_size,
            "ragged_rows": ragged,
        },
    }


@register_tool(
    "read_text",
    description="读取纯文本文件内容，支持字符偏移与长度截断。",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件路径，相对 workspace 根目录"},
            "encoding": {"type": "string", "description": "文件编码，默认 utf-8", "default": "utf-8"},
            "offset": {"type": "integer", "description": "起始字符偏移，≥0，默认 0", "default": 0, "minimum": 0},
            "max_chars": {
                "type": "integer",
                "description": f"最大返回字符数，1-{MAX_TEXT_CHARS}，默认 {DEFAULT_TEXT_CHARS}",
                "default": DEFAULT_TEXT_CHARS,
                "minimum": 1,
                "maximum": MAX_TEXT_CHARS,
            },
        },
        "required": ["path"],
    },
)
@guard
def read_text(
    path: str,
    encoding: str = "utf-8",
    offset: int = 0,
    max_chars: int = DEFAULT_TEXT_CHARS,
) -> dict:
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return error_result("INVALID_ARGS", "offset 必须是 ≥0 的整数", {"offset": offset})
    if not isinstance(max_chars, int) or not 1 <= max_chars <= MAX_TEXT_CHARS:
        return error_result(
            "INVALID_ARGS", f"max_chars 必须是 1-{MAX_TEXT_CHARS} 的整数", {"max_chars": max_chars}
        )

    target = resolve(path)

    if target.is_dir():
        return error_result("NOT_A_FILE", f"目标是目录，不是文件：{path}", {"path": path})

    size = target.stat().st_size
    if size > MAX_READ_BYTES:
        return error_result(
            "FILE_TOO_LARGE", f"文件超过 {MAX_READ_BYTES} 字节上限", {"path": path, "size": size}
        )

    with target.open("r", encoding=encoding) as fh:
        content = fh.read()

    total = len(content)
    sliced = content[offset : offset + max_chars]

    return {
        "ok": True,
        "data": {
            "path": to_workspace_relative(target),
            "encoding": encoding,
            "content": sliced,
            "total_chars": total,
            "returned_chars": len(sliced),
            "offset": offset,
            "truncated": (offset + len(sliced)) < total,
            "file_size": size,
        },
    }


@register_tool(
    "write_file",
    description="写入文件内容。标记为 dangerous，内核调用前必须先向用户二次确认。",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "目标路径，相对 workspace 根目录"},
            "content": {"type": "string", "description": "要写入的文本内容"},
            "mode": {"type": "string", "enum": ["overwrite", "append"], "description": "写入模式，默认 overwrite", "default": "overwrite"},
            "encoding": {"type": "string", "description": "写入编码，默认 utf-8", "default": "utf-8"},
            "create_dirs": {"type": "boolean", "description": "父目录不存在时自动创建，默认 true", "default": True},
        },
        "required": ["path", "content"],
    },
    dangerous=True,
)
@guard
def write_file(
    path: str,
    content: str,
    mode: str = "overwrite",
    encoding: str = "utf-8",
    create_dirs: bool = True,
) -> dict:
    if not isinstance(content, str):
        return error_result("INVALID_ARGS", "content 必须是字符串", {"type": type(content).__name__})
    if mode not in ("overwrite", "append"):
        return error_result("INVALID_ARGS", "mode 必须是 overwrite 或 append", {"mode": mode})

    size = check_write_size(content, encoding)
    target = resolve_for_write(path)

    parent = target.parent
    if not parent.exists():
        if not create_dirs:
            return error_result("FILE_NOT_FOUND", f"父目录不存在：{parent.name}", {"parent": str(parent)})
        parent.mkdir(parents=True, exist_ok=True)

    file_mode = "a" if mode == "append" else "w"
    with target.open(file_mode, encoding=encoding, newline="") as fh:
        fh.write(content)

    return {
        "ok": True,
        "data": {
            "path": to_workspace_relative(target),
            "bytes_written": size,
            "mode": mode,
            "encoding": encoding,
        },
    }
