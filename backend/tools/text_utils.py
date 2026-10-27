"""共享的文本与格式化辅助函数。

被 viz_tools（SVG 渲染）与 report_tools（HTML / Markdown 渲染）共用，
避免两个工具模块之间产生横向依赖。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

__all__ = ["escape_xml", "format_number", "timestamp_slug", "truncate"]


def escape_xml(text: Any) -> str:
    """XML / HTML 文本转义。"""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def format_number(value: Any) -> str:
    """数字展示格式化：整数不带小数点，大数加千分位。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)

    if number.is_integer() and abs(number) < 1e15:
        return f"{int(number):,}"
    if abs(number) >= 1000:
        return f"{number:,.1f}"
    if abs(number) < 0.01 and number != 0:
        return f"{number:.3g}"
    return f"{number:g}"


def timestamp_slug() -> str:
    """生成用于文件名的本地时间戳片段。"""
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def truncate(text: Any, max_chars: int) -> str:
    """超长文本截断并以省略号结尾。"""
    text = str(text)
    return text if len(text) <= max_chars else text[: max(1, max_chars - 1)] + "…"
