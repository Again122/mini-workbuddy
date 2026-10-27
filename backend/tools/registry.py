"""工具注册表。

提供全局字典注册表 + @register_tool 装饰器 + 基于 importlib 的包扫描自动注册。
新增工具只需在 backend/tools/ 下新建模块并用装饰器声明，无需改动本文件。

红线：不使用任何 Agent 编排框架，这里是纯字典 + 标准库实现。

## 对外接口兼容性（重要）

A 的 `backend/agent/executor.py` 通过三种方式依次查找工具：

1. `registry.get_tool(name)` 返回**可调用对象**  ← 本模块已满足
2. `registry.TOOLS` 或 `registry.REGISTRY` 是 name → callable 的 dict ← 本模块已满足
3. `getattr(registry, name)` 是 callable ← autodiscover() 后自动挂载，已满足

因此 `get_tool()` **必须返回 fn 本身而不是元数据字典**，否则 Executor 会静默
回退到 Mock，联调时看到的「成功」是假的。改动此文件时请保留该约定。
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import sys
from pathlib import Path
from typing import Any, Callable

_TOOLS: dict[str, dict[str, Any]] = {}
_SCANNED = False

# 供 A 的 Executor 作为兜底查找路径使用：name -> callable
TOOLS: dict[str, Callable[..., Any]] = {}

TOOLS_PACKAGE = Path(__file__).parent


class ToolError(Exception):
    """工具注册期错误。"""

    def __init__(self, message: str, detail: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail or {}


def register_tool(
    name: str,
    *,
    description: str,
    parameters: dict[str, Any] | None = None,
    dangerous: bool = False,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """声明并注册一个工具。

    Args:
        name: 工具的 canonical 名，必须与 docs/tools.md 一致
        description: 供内核生成函数描述
        parameters: JSON Schema 子集，描述入参
        dangerous: 为 True 时内核调用前需向用户二次确认

    Returns:
        装饰器，原样返回被装饰函数
    """
    if not name or not isinstance(name, str):
        raise ToolError("工具名不能为空", {"name": name})

    if name in _TOOLS:
        raise ToolError(f"工具名重复注册：{name}", {"name": name})

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        _TOOLS[name] = {
            "name": name,
            "description": description,
            "parameters": parameters
            or {"type": "object", "properties": {}, "required": []},
            "dangerous": dangerous,
            "fn": fn,
        }
        return fn

    return decorator


def _export() -> None:
    """把已注册工具导出为 TOOLS 字典，并挂到本模块的属性上。

    这样 A 的 Executor 无论走 get_tool / TOOLS / getattr 哪条路径，
    都能拿到真实工具，而不会回退到 Mock。
    """
    global TOOLS
    TOOLS = {name: meta["fn"] for name, meta in _TOOLS.items()}

    module = sys.modules.get(__name__)
    if module is not None:
        for name, meta in _TOOLS.items():
            setattr(module, name, meta["fn"])


def autodiscover(*, force: bool = False) -> None:
    """扫描 backend/tools/ 下所有模块，导入以触发 @register_tool 注册。

    跳过本模块自身与 sandbox / errors / csv_utils（纯工具模块，不含工具声明）。
    """
    global _SCANNED
    if _SCANNED and not force:
        return

    package_name = __name__.rpartition(".")[0] or "tools"
    # 纯工具/基础设施模块，不含 @register_tool 声明
    skip = {"registry", "sandbox", "errors", "csv_utils", "journal", "text_utils"}

    for module_info in pkgutil.iter_modules([str(TOOLS_PACKAGE)]):
        if module_info.name in skip or module_info.name.startswith("_"):
            continue
        importlib.import_module(f"{package_name}.{module_info.name}")

    _SCANNED = True
    _export()


def get_tool(name: str) -> Callable[..., Any] | None:
    """返回工具的**可调用对象**；未注册返回 None。

    注意：返回值必须是 callable，不能是元数据字典 —— A 的 Executor 依赖这一点。
    需要元数据请用 get_tool_meta()。
    """
    autodiscover()
    meta = _TOOLS.get(name)
    return meta["fn"] if meta else None


def get_tool_meta(name: str) -> dict[str, Any] | None:
    """返回工具元数据（不含 fn）；未注册返回 None。"""
    autodiscover()
    meta = _TOOLS.get(name)
    if meta is None:
        return None
    return {k: v for k, v in meta.items() if k != "fn"}


def list_tools() -> list[dict[str, Any]]:
    """返回不含 fn 的工具清单，可直接序列化给前端或内核。"""
    autodiscover()
    return [{k: v for k, v in tool.items() if k != "fn"} for tool in _TOOLS.values()]


def all_tools() -> dict[str, dict[str, Any]]:
    """返回含 fn 的完整注册表副本。"""
    autodiscover()
    return dict(_TOOLS)


def call_tool(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """按名调用工具，捕获所有异常并转成结构化错误。

    返回统一结构：
        {"ok": True,  "data": {...}}
        {"ok": False, "error": {"code": ..., "message": ..., "detail": {...}}}
    """
    autodiscover()
    args = args or {}

    tool = _TOOLS.get(name)
    if tool is None:
        return {
            "ok": False,
            "error": {
                "code": "INVALID_ARGS",
                "message": f"未注册的工具：{name}",
                "detail": {"available": sorted(_TOOLS)},
            },
        }

    if not isinstance(args, dict):
        return {
            "ok": False,
            "error": {
                "code": "INVALID_ARGS",
                "message": "参数必须是对象",
                "detail": {"received": type(args).__name__},
            },
        }

    fn = tool["fn"]
    try:
        # 只传函数显式声明的参数，避免多余 key 触发 TypeError
        sig = inspect.signature(fn)
        kwargs = {k: v for k, v in args.items() if k in sig.parameters}
        result = fn(**kwargs)
    except TypeError as exc:
        return {
            "ok": False,
            "error": {
                "code": "INVALID_ARGS",
                "message": f"参数不合法：{exc}",
                "detail": {"tool": name, "args": args},
            },
        }
    except Exception as exc:  # 兜底：任何异常都不能让内核崩掉
        code = getattr(exc, "code", "IO_ERROR")
        return {
            "ok": False,
            "error": {
                "code": code,
                "message": str(exc) or exc.__class__.__name__,
                "detail": {"tool": name, "type": exc.__class__.__name__},
            },
        }

    # 工具返回已是统一结构就直接用，否则包一层
    if isinstance(result, dict) and "ok" in result:
        return result
    return {"ok": True, "data": result}


def clear() -> None:
    """清空注册表，仅供测试使用。"""
    global _SCANNED, TOOLS
    _TOOLS.clear()
    TOOLS = {}
    _SCANNED = False


# 模块导入即完成注册，使 TOOLS 与模块属性在 import 后立刻可用。
# 放在文件末尾是必须的：各工具模块会 `from .registry import register_tool`，
# 只有 register_tool 已定义时反向导入才不会触发循环导入错误。
autodiscover()
