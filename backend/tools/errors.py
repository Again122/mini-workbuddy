"""工具错误类型与统一异常捕获装饰器。

设计目标：任何一个工具在任何输入下都不得向外抛出异常，
一律转成 {"ok": False, "error": {...}}，保证 Agent 内核不会因工具崩溃。
"""

from __future__ import annotations

import csv
import inspect
from typing import Any, Callable

DEFAULT_ERROR_CODE = "SANDBOX_VIOLATION"


class ToolInputError(Exception):
    """入参不合法，或目标路径类型不符。"""

    def __init__(self, code: str, message: str, detail: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}


class SandboxViolation(ToolInputError):
    """路径越界，或目标受保护禁止写入。"""

    def __init__(self, message: str, detail: dict | None = None) -> None:
        detail = detail or {}
        code = detail.get("code", DEFAULT_ERROR_CODE)
        super().__init__(code, message, detail)


def error_result(code: str, message: str, detail: dict | None = None) -> dict:
    return {"ok": False, "error": {"code": code, "message": message, "detail": detail or {}}}


def guard(fn: Callable[..., Any]) -> Callable[..., Any]:
    """把工具函数包一层，捕获所有异常并转成结构化错误。

    同时保留原函数的 __signature__，使 registry.call_tool 能按声明过滤入参。
    """

    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolInputError as exc:
            return error_result(exc.code, exc.message, exc.detail)
        except FileNotFoundError as exc:
            return error_result("FILE_NOT_FOUND", f"文件不存在：{exc.filename}", {"path": str(exc.filename)})
        except IsADirectoryError as exc:
            return error_result("IS_A_DIRECTORY", f"目标是目录：{exc.filename}", {"path": str(exc.filename)})
        except NotADirectoryError as exc:
            return error_result("NOT_A_DIRECTORY", f"目标不是目录：{exc.filename}", {"path": str(exc.filename)})
        except UnicodeDecodeError as exc:
            return error_result("ENCODING_ERROR", f"解码失败：{exc.reason}", {"encoding": exc.encoding})
        except UnicodeEncodeError as exc:
            return error_result("ENCODING_ERROR", f"编码失败：{exc.reason}", {"encoding": exc.encoding})
        except csv.Error as exc:
            return error_result("PARSE_ERROR", f"CSV 解析失败：{exc}", {})
        except PermissionError as exc:
            return error_result("IO_ERROR", f"权限不足：{exc}", {})
        except OSError as exc:
            return error_result("IO_ERROR", f"读写失败：{exc}", {"errno": exc.errno})
        except Exception as exc:  # 兜底
            return error_result(
                "IO_ERROR",
                str(exc) or exc.__class__.__name__,
                {"type": exc.__class__.__name__},
            )

    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    wrapper.__signature__ = inspect.signature(fn)
    return wrapper
