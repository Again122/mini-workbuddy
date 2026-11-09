"""沙箱路径校验。

所有涉及文件读写的工具都必须通过本模块的 resolve() 拿到安全路径，
任何越界尝试统一抛 SandboxViolation，由工具层捕获后转成结构化错误。

根目录固定为 backend/workspace/，通过 __file__ 上溯得到，不依赖进程 CWD。
"""

from __future__ import annotations

import os
from pathlib import Path

from backend.paths import resource_root, workspace_root

from .errors import SandboxViolation

# PyInstaller onefile extracts code/resources under sys._MEIPASS.
BACKEND_ROOT = (resource_root() / "backend").resolve()
WORKSPACE_ROOT = workspace_root()

MAX_WRITE_BYTES = 5 * 1024 * 1024
MAX_READ_BYTES = 8 * 1024 * 1024

# 写入类工具禁止覆盖的源码路径（相对仓库根）
PROTECTED_REL_PATHS = frozenset(
    {
        "backend/tools/sandbox.py",
        "backend/tools/registry.py",
        "backend/tools/file_tools.py",
        "backend/server.py",
    }
)


__all__ = [
    "SandboxViolation",
    "WORKSPACE_ROOT",
    "MAX_READ_BYTES",
    "MAX_WRITE_BYTES",
    "resolve",
    "resolve_for_write",
    "check_write_size",
    "to_workspace_relative",
]


def _reject_absolute(raw: str) -> None:
    """拒绝绝对路径与 Windows 盘符路径。"""
    if Path(raw).is_absolute() or raw.startswith(("/", "\\")):
        raise SandboxViolation(
            "禁止使用绝对路径，请提供相对 workspace 目录的路径",
            {"path": raw, "root": str(WORKSPACE_ROOT)},
        )
    # Windows 盘符，如 C:\Users\... 或 C:/Users/...
    if len(raw) >= 2 and raw[1] == ":":
        raise SandboxViolation(
            "禁止使用盘符路径，请提供相对 workspace 目录的路径",
            {"path": raw, "root": str(WORKSPACE_ROOT)},
        )


def _reject_null_byte(raw: str) -> None:
    if "\x00" in raw:
        raise SandboxViolation("路径包含非法空字节", {"path": repr(raw)})


def resolve(raw: str, *, must_exist: bool = True) -> Path:
    """把用户传入的相对路径解析为 workspace 内的安全绝对路径。

    Args:
        raw: 相对 workspace 根目录的路径
        must_exist: 为 True 时，路径不存在抛 SandboxViolation

    Raises:
        SandboxViolation: 空路径、绝对路径、含空字节、越界逃逸
    """
    if raw is None or not isinstance(raw, str):
        raise SandboxViolation("路径参数缺失或类型错误", {"path": raw})

    stripped = raw.strip()
    if not stripped:
        raise SandboxViolation("路径参数不能为空", {"path": raw})

    _reject_null_byte(stripped)
    _reject_absolute(stripped)

    # resolve() 会展开 .. 与符号链接，得到真实绝对路径
    try:
        target = (WORKSPACE_ROOT / stripped).resolve()
    except (OSError, RuntimeError) as exc:  # 符号链接环路等
        raise SandboxViolation(f"路径解析失败：{exc}", {"path": raw}) from exc

    # commonpath 校验：目标必须在根目录内部（含根目录自身）
    try:
        inside = os.path.commonpath([str(WORKSPACE_ROOT), str(target)]) == str(
            WORKSPACE_ROOT
        )
    except ValueError:  # 不同盘符
        inside = False

    if not inside:
        raise SandboxViolation(
            "路径越界：禁止访问 workspace 之外的文件",
            {"path": raw, "resolved": str(target), "root": str(WORKSPACE_ROOT)},
        )

    if must_exist and not target.exists():
        raise SandboxViolation(
            f"路径不存在：{raw}",
            {"path": raw, "resolved": str(target), "code": "FILE_NOT_FOUND"},
        )

    return target


def resolve_for_write(raw: str) -> Path:
    """解析写入目标路径，额外做大小与保护文件校验。"""
    target = resolve(raw, must_exist=False)

    if target.exists() and target.is_dir():
        raise SandboxViolation(
            "目标是目录，不能作为文件写入",
            {"path": raw, "resolved": str(target), "code": "IS_A_DIRECTORY"},
        )

    rel = _relative_to_repo(target)
    if rel in PROTECTED_REL_PATHS:
        raise SandboxViolation(
            "该路径受保护，禁止写入",
            {"path": raw, "resolved": str(target), "code": "SANDBOX_VIOLATION"},
        )

    return target


def check_write_size(content: str, encoding: str = "utf-8") -> int:
    """校验写入内容大小，返回字节数。超限抛 SandboxViolation。"""
    try:
        size = len(content.encode(encoding))
    except (LookupError, UnicodeEncodeError) as exc:
        raise SandboxViolation(f"编码失败：{exc}", {"encoding": encoding}) from exc

    if size > MAX_WRITE_BYTES:
        raise SandboxViolation(
            f"内容超出单文件上限 {MAX_WRITE_BYTES} 字节",
            {"size": size, "limit": MAX_WRITE_BYTES, "code": "FILE_TOO_LARGE"},
        )
    return size


def to_workspace_relative(path: Path) -> str:
    """把绝对路径转回相对 workspace 的展示路径（POSIX 分隔符）。"""
    try:
        return path.resolve().relative_to(WORKSPACE_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _relative_to_repo(path: Path) -> str:
    try:
        return path.resolve().relative_to(BACKEND_ROOT.parent).as_posix()
    except ValueError:
        return path.as_posix()
