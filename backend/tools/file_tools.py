"""基础文件工具：list_files / read_csv / read_text / write_file / write_code_file。

约定：
1. 所有路径必须经 sandbox 校验，越界抛 SandboxViolation
2. 所有异常由 errors.guard 捕获，返回统一结构
   {"ok": True, "data": ...} / {"ok": False, "error": {...}}
3. write_file 与 write_code_file 标记 dangerous=True，供内核接入二次确认
"""

from __future__ import annotations

import csv
import mimetypes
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
MAX_PROMPT_PREVIEW_ROWS = 5
MAX_PROMPT_FILE_ITEMS = 10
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

    candidates: list[dict] = []
    total_count = 0
    for item in iterator:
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
        total_count += 1
        candidates.append(
            {
                "name": item.name,
                "path": to_workspace_relative(item),
                "type": "dir" if is_dir else "file",
                "size": None if is_dir else stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
            }
        )

    output_limit = min(limit, MAX_PROMPT_FILE_ITEMS)
    if total_count > MAX_PROMPT_FILE_ITEMS:
        # Pattern filtering already keeps relevant names; newest entries win when truncating.
        candidates.sort(
            key=lambda e: (e["type"] == "dir", e["mtime"], e["name"].lower()),
            reverse=True,
        )
    else:
        candidates.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))

    entries = candidates[:output_limit]
    omitted_count = max(0, total_count - len(entries))
    message = (
        f"共发现 {total_count} 个匹配条目，仅返回最新的 {len(entries)} 个，"
        f"其余 {omitted_count} 个已省略。"
        if omitted_count
        else f"共发现 {total_count} 个匹配条目。"
    )

    return {
        "ok": True,
        "data": {
            "path": to_workspace_relative(target),
            "entries": entries,
            "count": len(entries),
            "total_count": total_count,
            "omitted_count": omitted_count,
            "truncated": omitted_count > 0,
            "message": message,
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

    sample_count = min(len(rows), preview_rows, MAX_PROMPT_PREVIEW_ROWS)
    preview = [[row.get(col, "") for col in columns] for row in rows[:sample_count]]
    rel_path = to_workspace_relative(target)

    # read_csv 不产出文件，但仍要登记输入：下游 clean_data / compute_stats
    # 常用 `input_step: "step-1"` 引用它读过的那个 CSV。
    journal_record("read_csv", outputs=[], inputs=[target], note=f"rows={len(rows)}")
    message = (
        f"数据已存入本地，路径为 {rel_path}，共 {len(rows)} 行；"
        f"为控制上下文只返回前 {sample_count} 行样本。"
        "如需处理请直接调用 clean_data、compute_stats 等工具，"
        "后续如需重新查看数据请再次调用 read_csv。"
    )

    return {
        "ok": True,
        "data": {
            "path": rel_path,
            "encoding": encoding,
            "delimiter": delimiter,
            "columns": columns,
            "row_count": len(rows),
            "sample_rows": sample_count,
            "preview": preview,
            "file_size": target.stat().st_size,
            "ragged_rows": ragged,
            "message": message,
            "reload_hint": f'如需详细数据，请调用 read_csv(path="{rel_path}")。',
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
    "write_code_file",
    description="保存代码文件。用于 HTML/CSS/JavaScript/Python 等代码生成任务，写入前必须由用户确认。",
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "代码文件保存路径，相对 workspace 根目录，例如 output/snake.html",
            },
            "content": {
                "type": "string",
                "description": "完整代码内容；必须作为 JSON 字符串传入，保留换行、引号和反斜杠",
            },
            "language": {
                "type": "string",
                "description": "代码语言，例如 html、css、javascript、python、json",
            },
            "create_dirs": {
                "type": "boolean",
                "description": "父目录不存在时自动创建，默认 true",
                "default": True,
            },
        },
        "required": ["path", "content", "language"],
    },
    dangerous=True,
)
@guard
def write_code_file(
    path: str,
    content: str,
    language: str,
    create_dirs: bool = True,
) -> dict:
    if not isinstance(content, str):
        return error_result("INVALID_ARGS", "content 必须是字符串", {"type": type(content).__name__})
    normalized_language = str(language or "").strip().lower()
    if not normalized_language or len(normalized_language) > 64:
        return error_result("INVALID_ARGS", "language 必须是非空字符串且不超过 64 字符", {"language": language})

    size = check_write_size(content)
    target = resolve_for_write(path)
    if target.exists() and target.is_dir():
        return error_result("IS_A_DIRECTORY", f"目标是目录：{path}", {"path": path})

    parent = target.parent
    if not parent.exists():
        if not create_dirs:
            return error_result("FILE_NOT_FOUND", f"父目录不存在：{parent.name}", {"parent": str(parent)})
        parent.mkdir(parents=True, exist_ok=True)

    target.write_text(content, encoding="utf-8", newline="")
    rel_path = to_workspace_relative(target)
    mime = {
        "html": "text/html",
        "htm": "text/html",
        "css": "text/css",
        "javascript": "application/javascript",
        "js": "application/javascript",
        "typescript": "application/typescript",
        "ts": "application/typescript",
        "python": "text/x-python",
        "py": "text/x-python",
        "json": "application/json",
        "markdown": "text/markdown",
        "md": "text/markdown",
    }.get(normalized_language) or mimetypes.guess_type(target.name)[0] or "text/plain"

    journal_record(
        "write_code_file",
        outputs=[target],
        note=f"language={normalized_language}",
    )

    return {
        "ok": True,
        "data": {
            "path": rel_path,
            "language": normalized_language,
            "bytes_written": size,
            "encoding": "utf-8",
            "mime": mime,
            "artifact": {
                "name": target.name,
                "path": rel_path,
                "mime": mime,
                "size": target.stat().st_size,
            },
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
