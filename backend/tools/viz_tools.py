"""可视化工具：make_chart。

## 为什么不用 matplotlib

本项目依赖清单刻意保持精简（fastapi / uvicorn / openai / pydantic），
且当前网络受限无法可靠安装重量级依赖。因此这里用**纯标准库**手写 SVG 渲染器：

1. 零新增依赖，A 的 requirements.txt 无需改动
2. 中文字体由浏览器渲染，不存在 matplotlib 的字体缺失方块问题
3. 输出是矢量文本，体积小且可无损缩放

输出格式由 PNG 改为 **SVG**（`mime: image/svg+xml`），
docs/tools.md 已同步更新。
"""

from __future__ import annotations

import math
import statistics
from collections import OrderedDict
from datetime import datetime
from typing import Any

from .csv_utils import as_list, is_number, read_rows, resolve_column
from .errors import error_result, guard
from .journal import record as journal_record
from .journal import resolve_input
from .registry import register_tool
from .text_utils import escape_xml, format_number, timestamp_slug, truncate
from .sandbox import check_write_size, resolve_for_write, to_workspace_relative

CHART_TYPES = ("bar", "line", "pie", "scatter", "hist")
AGG_FUNCS = ("none", "sum", "mean", "count", "max", "min")

FONT_STACK = (
    "ui-sans-serif,-apple-system,'Segoe UI','Microsoft YaHei','PingFang SC',sans-serif"
)

C_BG = "#ffffff"
C_GRID = "#eceff3"
C_AXIS = "#98a5b3"
C_TEXT = "#2e3a47"
C_TEXT_DIM = "#68778a"

PALETTE = (
    "#4b7bec",
    "#26de81",
    "#fd9644",
    "#fc5c65",
    "#a55eea",
    "#2bcbba",
    "#f7b731",
    "#45aaf2",
)


MIN_WIDTH, MAX_WIDTH = 320, 2400
MIN_HEIGHT, MAX_HEIGHT = 240, 1600


def _text_width(text: str, font_size: float) -> float:
    """粗略估算文本宽度：CJK 按 1 em，其余按 0.56 em。"""
    width = 0.0
    for char in str(text):
        width += font_size * (1.0 if ord(char) > 0x2E80 else 0.56)
    return width


def _nice_ticks(vmin: float, vmax: float, count: int = 5) -> list[float]:
    """生成人类友好的刻度值。"""
    if not math.isfinite(vmin) or not math.isfinite(vmax):
        return [0.0, 1.0]
    if vmax <= vmin:
        vmax = vmin + 1.0 if vmin == 0 else abs(vmin) * 0.2 or 1.0

    raw_step = (vmax - vmin) / max(1, count)
    if raw_step <= 0:
        return [vmin, vmax]

    magnitude = 10.0 ** math.floor(math.log10(raw_step))
    normalized = raw_step / magnitude

    for candidate in (1.0, 2.0, 2.5, 5.0, 10.0):
        if normalized <= candidate:
            step = candidate * magnitude
            break
    else:
        step = 10.0 * magnitude

    start = math.floor(vmin / step) * step
    end = math.ceil(vmax / step) * step

    ticks: list[float] = []
    current = start
    guard_index = 0
    while current <= end + step * 1e-9 and guard_index < 100:
        ticks.append(round(current, 10))
        current += step
        guard_index += 1

    return ticks or [vmin, vmax]


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _svg_open(width: int, height: int) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="{FONT_STACK}">',
        f'<rect width="{width}" height="{height}" fill="{C_BG}"/>',
    ]


def _svg_title(text: str, width: int, y: float = 34) -> list[str]:
    if not text:
        return []
    return [
        f'<text x="{width / 2:.1f}" y="{y:.1f}" font-size="17" font-weight="600" '
        f'fill="{C_TEXT}" text-anchor="middle">{escape_xml(text)}</text>'
    ]


def _svg_axes(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    x_labels: list[str],
    y_ticks: list[float],
    y_scale,
    rotate_labels: bool,
) -> list[str]:
    """画坐标轴、网格与刻度标签。y_scale 把数值映射成画布 y 坐标。"""
    parts: list[str] = []

    # 网格 + Y 轴刻度
    for tick in y_ticks:
        gy = y_scale(tick)
        parts.append(
            f'<line x1="{x0:.1f}" y1="{gy:.1f}" x2="{x1:.1f}" y2="{gy:.1f}" '
            f'stroke="{C_GRID}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x0 - 9:.1f}" y="{gy + 4:.1f}" font-size="11" '
            f'fill="{C_TEXT_DIM}" text-anchor="end">{escape_xml(format_number(tick))}</text>'
        )

    # 轴线
    parts.append(
        f'<line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x0:.1f}" y2="{y1:.1f}" '
        f'stroke="{C_AXIS}" stroke-width="1.2"/>'
    )
    parts.append(
        f'<line x1="{x0:.1f}" y1="{y1:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" '
        f'stroke="{C_AXIS}" stroke-width="1.2"/>'
    )

    # X 轴标签
    if not x_labels:
        return parts

    slot = (x1 - x0) / len(x_labels)
    for index, label in enumerate(x_labels):
        cx = x0 + slot * (index + 0.5)
        # y0 是基线（画布底部），标签画在它下方
        cy = y0 + 20
        if rotate_labels:
            parts.append(
                f'<text x="{cx:.1f}" y="{cy:.1f}" font-size="11" fill="{C_TEXT_DIM}" '
                f'text-anchor="end" transform="rotate(-32 {cx:.1f} {cy:.1f})">'
                f"{escape_xml(truncate(label, 12))}</text>"
            )
        else:
            parts.append(
                f'<text x="{cx:.1f}" y="{cy:.1f}" font-size="11" fill="{C_TEXT_DIM}" '
                f'text-anchor="middle">{escape_xml(truncate(label, 14))}</text>'
            )

    return parts


def _legend(
    x: float,
    y: float,
    labels: list[str],
    palette: tuple[str, ...],
) -> list[str]:
    parts: list[str] = []
    for index, label in enumerate(labels):
        ly = y + index * 22
        color = palette[index % len(palette)]
        parts.append(
            f'<rect x="{x:.1f}" y="{ly - 9:.1f}" width="11" height="11" rx="3" fill="{color}"/>'
        )
        parts.append(
            f'<text x="{x + 18:.1f}" y="{ly:.1f}" font-size="12" fill="{C_TEXT}">'
            f"{escape_xml(label)}</text>"
        )
    return parts


def _render_bar(
    labels: list[str],
    series: list[tuple[str, list[float]]],
    y_ticks: list[float],
    *,
    width: int,
    height: int,
    title: str,
    palette: tuple[str, ...],
) -> list[str]:
    parts = _svg_open(width, height)
    parts += _svg_title(title, width)

    left, right, top, bottom = 78, 24, 62, 74
    x0, y0 = left, height - bottom
    x1, y1 = width - right, top

    vmin, vmax = y_ticks[0], y_ticks[-1]
    span = (vmax - vmin) or 1.0

    def y_scale(value: float) -> float:
        return y0 - (value - vmin) / span * (y0 - y1)

    rotate = len(labels) > 5 or any(_text_width(lbl, 11) > 46 for lbl in labels)
    parts += _svg_axes(x0, y0, x1, y1, labels, y_ticks, y_scale, rotate)

    if not labels:
        return parts + ["</svg>"]

    slot = (x1 - x0) / len(labels)
    series_count = max(1, len(series))
    group_gap = slot * 0.18
    bar_width = (slot - group_gap) / series_count

    for series_index, (series_name, values) in enumerate(series):
        color = palette[series_index % len(palette)]
        for index, value in enumerate(values):
            group_start = x0 + slot * index + group_gap / 2
            bx = group_start + bar_width * series_index
            y_value = y_scale(value)
            height_px = max(0.0, y_scale(max(vmin, 0.0)) - y_value)
            parts.append(
                f'<rect x="{bx:.1f}" y="{y_value:.1f}" width="{bar_width:.1f}" '
                f'height="{height_px:.1f}" rx="2" fill="{color}"/>'
            )
            if series_count == 1:
                parts.append(
                    f'<text x="{bx + bar_width / 2:.1f}" y="{y_value - 6:.1f}" font-size="11" '
                    f'fill="{C_TEXT_DIM}" text-anchor="middle">{escape_xml(format_number(value))}</text>'
                )

    if series_count > 1:
        parts += _legend(x1 + 4, top + 6, [name for name, _ in series], palette)

    return parts + ["</svg>"]


def _render_line(
    labels: list[str],
    series: list[tuple[str, list[float]]],
    y_ticks: list[float],
    *,
    width: int,
    height: int,
    title: str,
    palette: tuple[str, ...],
) -> list[str]:
    parts = _svg_open(width, height)
    parts += _svg_title(title, width)

    left, right, top, bottom = 78, 24, 62, 74
    x0, y0 = left, height - bottom
    x1, y1 = width - right, top

    vmin, vmax = y_ticks[0], y_ticks[-1]
    span = (vmax - vmin) or 1.0

    def y_scale(value: float) -> float:
        return y0 - (value - vmin) / span * (y0 - y1)

    rotate = len(labels) > 5 or any(_text_width(lbl, 11) > 46 for lbl in labels)
    parts += _svg_axes(x0, y0, x1, y1, labels, y_ticks, y_scale, rotate)

    count = len(labels)
    if count == 0:
        return parts + ["</svg>"]

    step = (x1 - x0) / count

    def x_pos(index: int) -> float:
        return x0 + step * (index + 0.5)

    for series_index, (_, values) in enumerate(series):
        color = palette[series_index % len(palette)]
        points = " ".join(
            f"{x_pos(i):.1f},{y_scale(v):.1f}" for i, v in enumerate(values)
        )
        parts.append(
            f'<polyline points="{points}" fill="none" stroke="{color}" '
            f'stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round"/>'
        )
        for index, value in enumerate(values):
            parts.append(
                f'<circle cx="{x_pos(index):.1f}" cy="{y_scale(value):.1f}" r="3.4" fill="{color}"/>'
            )

    return parts + ["</svg>"]


def _render_scatter(
    labels: list[str],
    series: list[tuple[str, list[float]]],
    *,
    width: int,
    height: int,
    title: str,
    palette: tuple[str, ...],
) -> list[str]:
    parts = _svg_open(width, height)
    parts += _svg_title(title, width)

    left, right, top, bottom = 78, 24, 62, 74
    x0, y0 = left, height - bottom
    x1, y1 = width - right, top

    values = [v for _, series_values in series for v in series_values]
    if values:
        vmin, vmax = min(values), max(values)
        if vmax == vmin:
            vmax = vmin + 1.0
    else:
        vmin, vmax = 0.0, 1.0

    y_ticks = _nice_ticks(vmin, vmax, 5)
    span = (y_ticks[-1] - y_ticks[0]) or 1.0

    def y_scale(value: float) -> float:
        return y0 - (value - y_ticks[0]) / span * (y0 - y1)

    rotate = len(labels) > 5 or any(_text_width(lbl, 11) > 46 for lbl in labels)
    parts += _svg_axes(x0, y0, x1, y1, labels, y_ticks, y_scale, rotate)

    count = len(labels)
    if count == 0:
        return parts + ["</svg>"]

    step = (x1 - x0) / count
    for series_index, (_, series_values) in enumerate(series):
        color = palette[series_index % len(palette)]
        for index, value in enumerate(series_values):
            parts.append(
                f'<circle cx="{x0 + step * (index + 0.5):.1f}" cy="{y_scale(value):.1f}" '
                f'r="4.2" fill="{color}" fill-opacity="0.75"/>'
            )

    return parts + ["</svg>"]


def _render_pie(
    labels: list[str],
    values: list[float],
    *,
    width: int,
    height: int,
    title: str,
    palette: tuple[str, ...],
) -> list[str]:
    parts = _svg_open(width, height)
    parts += _svg_title(title, width)

    total = sum(values)
    if total <= 0 or not labels:
        parts.append(
            f'<text x="{width / 2:.1f}" y="{height / 2:.1f}" font-size="13" '
            f'fill="{C_TEXT_DIM}" text-anchor="middle">无可绘制的数据</text>'
        )
        return parts + ["</svg>"]

    legend_width = 170
    chart_width = max(120, width - 40 - legend_width)
    cx = 20 + chart_width / 2
    cy = 62 + (height - 62 - 30) / 2
    radius = max(10.0, min(chart_width, height - 92) / 2)

    start = -math.pi / 2
    for index, value in enumerate(values):
        fraction = value / total
        end = start + fraction * 2 * math.pi
        color = palette[index % len(palette)]

        if len(values) == 1:
            parts.append(
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius:.1f}" fill="{color}"/>'
            )
        else:
            x1 = cx + radius * math.cos(start)
            y1 = cy + radius * math.sin(start)
            x2 = cx + radius * math.cos(end)
            y2 = cy + radius * math.sin(end)
            large_arc = 1 if (end - start) > math.pi else 0
            parts.append(
                f'<path d="M {cx:.1f} {cy:.1f} L {x1:.1f} {y1:.1f} '
                f'A {radius:.1f} {radius:.1f} 0 {large_arc} 1 {x2:.1f} {y2:.1f} Z" '
                f'fill="{color}" stroke="{C_BG}" stroke-width="1.6"/>'
            )

        if fraction >= 0.03:
            mid = (start + end) / 2
            lx = cx + radius * 0.68 * math.cos(mid)
            ly = cy + radius * 0.68 * math.sin(mid)
            parts.append(
                f'<text x="{lx:.1f}" y="{ly:.1f}" font-size="12" fill="{C_BG}" '
                f'text-anchor="middle" dominant-baseline="middle">'
                f"{escape_xml(truncate(labels[index], 10))} {fraction * 100:.1f}%</text>"
            )

        start = end

    parts += _legend(width - legend_width + 8, 78, labels, palette)

    return parts + ["</svg>"]


def _render_hist(
    values: list[float],
    *,
    bins: int,
    width: int,
    height: int,
    title: str,
    x_label: str,
) -> list[str]:
    parts = _svg_open(width, height)
    parts += _svg_title(title, width)

    left, right, top, bottom = 78, 24, 62, 74
    x0, y0 = left, height - bottom
    x1, y1 = width - right, top

    if not values:
        parts.append(
            f'<text x="{width / 2:.1f}" y="{height / 2:.1f}" font-size="13" '
            f'fill="{C_TEXT_DIM}" text-anchor="middle">无可绘制的数据</text>'
        )
        return parts + ["</svg>"]

    vmin, vmax = min(values), max(values)
    if vmax == vmin:
        vmax = vmin + 1.0

    counts = [0] * bins
    width_bin = (vmax - vmin) / bins
    for value in values:
        index = int((value - vmin) / width_bin)
        if index >= bins:
            index = bins - 1
        counts[index] += 1

    y_ticks = _nice_ticks(0, max(counts), 5)
    span = (y_ticks[-1] - y_ticks[0]) or 1.0

    def y_scale(value: float) -> float:
        return y0 - (value - y_ticks[0]) / span * (y0 - y1)

    labels = [f"{vmin + width_bin * (i + 0.5):g}" for i in range(bins)]
    rotate = bins > 6
    parts += _svg_axes(x0, y0, x1, y1, labels, y_ticks, y_scale, rotate)

    slot = (x1 - x0) / bins
    bar_width = slot * 0.82
    for index, count in enumerate(counts):
        bx = x0 + slot * index + (slot - bar_width) / 2
        y_value = y_scale(count)
        height_px = max(0.0, y_scale(y_ticks[0]) - y_value)
        parts.append(
            f'<rect x="{bx:.1f}" y="{y_value:.1f}" width="{bar_width:.1f}" '
            f'height="{height_px:.1f}" rx="2" fill="{PALETTE[0]}"/>'
        )
        if count:
            parts.append(
                f'<text x="{bx + bar_width / 2:.1f}" y="{y_value - 6:.1f}" font-size="11" '
                f'fill="{C_TEXT_DIM}" text-anchor="middle">{count}</text>'
            )

    if x_label:
        parts.append(
            f'<text x="{(x0 + x1) / 2:.1f}" y="{height - 12:.1f}" font-size="11" '
            f'fill="{C_TEXT_DIM}" text-anchor="middle">{escape_xml(x_label)}</text>'
        )

    return parts + ["</svg>"]


@register_tool(
    "make_chart",
    description="按 CSV 数据生成图表，输出 SVG 矢量图产物（无需 matplotlib 等外部依赖）。",
    parameters={
        "type": "object",
        "properties": {
            "input_path": {"type": "string", "description": "输入 CSV，相对 workspace 根目录；省略时自动解析上游产物"},
            "input_step": {"type": "string", "description": "上游步骤 id（A 的 Mock 计划使用）；未给 input_path 时用于解析输入"},
            "chart_type": {"type": "string", "enum": list(CHART_TYPES), "description": "图表类型：bar / line / pie / scatter / hist", "default": "bar"},
            "x": {"type": "string", "description": "X 轴列名（hist 时为被分箱的 numeric 列）"},
            "y": {"type": ["string", "array"], "items": {"type": "string"}, "description": "Y 轴列名，可多列；省略时取全部数值列"},
            "title": {"type": "string", "description": "图表标题", "default": ""},
            "output_path": {"type": "string", "description": "输出 SVG 路径，默认 output/chart_<时间戳>.svg"},
            "agg": {"type": "string", "enum": list(AGG_FUNCS), "description": "X 重复时的聚合方式，默认 none（有重复时自动 sum）", "default": "none"},
            "width": {"type": "integer", "description": "画布宽度，320-2400，默认 880", "default": 880, "minimum": MIN_WIDTH, "maximum": MAX_WIDTH},
            "height": {"type": "integer", "description": "画布高度，240-1600，默认 480", "default": 480, "minimum": MIN_HEIGHT, "maximum": MAX_HEIGHT},
            "top_n": {"type": "integer", "description": "仅取前 N 个分组，1-50；省略表示全部", "minimum": 1, "maximum": 50},
            "descending": {"type": "boolean", "description": "排序方向，默认 true（降序）", "default": True},
        },
        "required": [],
    },
)
@guard
def make_chart(
    input_path: str | None = None,
    input_step: str | None = None,
    chart_type: str = "bar",
    x: str | None = None,
    y: str | list[str] | None = None,
    title: str = "",
    output_path: str | None = None,
    agg: str = "none",
    width: int = 880,
    height: int = 480,
    top_n: int | None = None,
    descending: bool = True,
) -> dict:
    # ---------- 参数校验 ----------
    chart_type = str(chart_type or "bar").strip().lower()
    if chart_type not in CHART_TYPES:
        return error_result(
            "INVALID_ARGS", f"chart_type 必须是 {list(CHART_TYPES)} 之一", {"chart_type": chart_type}
        )

    if agg not in AGG_FUNCS:
        return error_result("INVALID_ARGS", f"agg 必须是 {list(AGG_FUNCS)} 之一", {"agg": agg})

    if not isinstance(width, int) or not MIN_WIDTH <= width <= MAX_WIDTH:
        return error_result("INVALID_ARGS", f"width 必须是 {MIN_WIDTH}-{MAX_WIDTH} 的整数", {"width": width})
    if not isinstance(height, int) or not MIN_HEIGHT <= height <= MAX_HEIGHT:
        return error_result("INVALID_ARGS", f"height 必须是 {MIN_HEIGHT}-{MAX_HEIGHT} 的整数", {"height": height})
    if top_n is not None and (not isinstance(top_n, int) or not 1 <= top_n <= 50):
        return error_result("INVALID_ARGS", "top_n 必须是 1-50 的整数", {"top_n": top_n})

    # ---------- 输入解析 ----------
    if isinstance(input_path, str) and input_path.strip():
        resolved_path, source, _ = input_path.strip(), "explicit", None
    else:
        resolved_path, source, _ = resolve_input(None, input_step, suffix=".csv")

    if not resolved_path:
        return error_result(
            "INVALID_ARGS",
            "缺少 input_path，且 workspace 下未找到可自动使用的 CSV",
            {"workspace": str(WORKSPACE_ROOT)},
        )

    target, columns, rows, _ = read_rows(resolved_path)

    if not rows:
        return error_result("PARSE_ERROR", f"CSV 没有数据行：{resolved_path}", {"path": resolved_path})

    # ---------- 列解析 ----------
    x_col = resolve_column(x, columns) if x else None
    if x and x_col is None:
        return error_result(
            "INVALID_ARGS", f"x 列不存在：{x}", {"available": columns}
        )
    if x_col is None:
        x_col = _pick_category_column(columns, rows)

    y_names = as_list(y)
    y_cols: list[str] = []
    for name in y_names:
        resolved = resolve_column(name, columns)
        if resolved is None:
            return error_result(
                "INVALID_ARGS", f"y 列不存在：{name}", {"available": columns}
            )
        y_cols.append(resolved)

    if not y_cols:
        y_cols = _detect_numeric_columns(rows, columns)
        if x_col in y_cols:
            y_cols.remove(x_col)

    if not y_cols:
        return error_result(
            "INVALID_ARGS", "未找到可用于绘图的数值列", {"available": columns}
        )

    # ---------- 聚合 ----------
    effective_agg = agg
    if chart_type in ("bar", "line", "pie"):
        if effective_agg == "none" and _has_duplicates(rows, x_col):
            effective_agg = "sum"

    labels, series = _group_series(rows, x_col, y_cols, effective_agg)

    # ---------- 排序与截断 ----------
    if descending is not None and series:
        order = sorted(
            range(len(labels)),
            key=lambda i: series[0][1][i],
            reverse=bool(descending),
        )
        labels = [labels[i] for i in order]
        series = [(name, [values[i] for i in order]) for name, values in series]

    if top_n is not None:
        labels = labels[:top_n]
        series = [(name, values[:top_n]) for name, values in series]

    # ---------- 渲染 ----------
    if not labels:
        return error_result("PARSE_ERROR", "聚合后没有可绘制的数据", {"path": resolved_path})

    all_values = [v for _, values in series for v in values]
    if chart_type == "hist":
        numeric_values = _to_float_list(rows, y_cols[0])
        parts = _render_hist(
            numeric_values,
            bins=max(1, min(20, top_n or 10)),
            width=width,
            height=height,
            title=title or f"{y_cols[0]} 分布",
            x_label=y_cols[0],
        )
    elif chart_type == "pie":
        parts = _render_pie(
            labels,
            series[0][1],
            width=width,
            height=height,
            title=title or f"{y_cols[0]} 占比",
            palette=PALETTE,
        )
    elif chart_type == "scatter":
        parts = _render_scatter(
            labels,
            series,
            width=width,
            height=height,
            title=title or f"{y_cols[0]} 分布",
            palette=PALETTE,
        )
    elif chart_type == "line":
        parts = _render_line(
            labels,
            series,
            _nice_ticks(min(all_values), max(all_values), 5),
            width=width,
            height=height,
            title=title or f"{y_cols[0]} 趋势",
            palette=PALETTE,
        )
    else:
        parts = _render_bar(
            labels,
            series,
            _nice_ticks(min(0.0, min(all_values)), max(all_values), 5),
            width=width,
            height=height,
            title=title or f"{y_cols[0]} 对比",
            palette=PALETTE,
        )

    svg = "\n".join(parts)

    if output_path and str(output_path).strip():
        rel_output = str(output_path).strip()
    else:
        rel_output = f"output/chart_{timestamp_slug()}.svg"

    if not rel_output.lower().endswith(".svg"):
        rel_output += ".svg"

    out_target = resolve_for_write(rel_output)
    out_target.parent.mkdir(parents=True, exist_ok=True)
    check_write_size(svg)
    out_target.write_text(svg, encoding="utf-8")
    out_size = out_target.stat().st_size

    journal_record(
        "make_chart",
        outputs=[out_target],
        inputs=[target],
        note=f"type={chart_type}",
    )

    return {
        "ok": True,
        "data": {
            "input_path": to_workspace_relative(target),
            "output_path": to_workspace_relative(out_target),
            "resolved_from": source,
            "chart_type": chart_type,
            "mime": "image/svg+xml",
            "size": out_size,
            "x": x_col,
            "y": y_cols,
            "agg_applied": effective_agg,
            "points": len(labels),
            "spec": {"x": x_col, "y": y_cols, "agg": effective_agg},
            "artifact": {
                "name": out_target.name,
                "path": to_workspace_relative(out_target),
                "mime": "image/svg+xml",
                "size": out_size,
            },
        },
    }


def _pick_category_column(columns: list[str], rows: list[dict]) -> str | None:
    """优先选基数低的非数值列作为分类轴；没有就退回第一列。"""
    if not columns:
        return None

    best = None
    best_cardinality = None
    for col in columns:
        values = [str(r.get(col, "")).strip() for r in rows if str(r.get(col, "")).strip()]
        if not values:
            continue
        if all(is_number(v) for v in values):
            continue
        cardinality = len(set(values))
        if best_cardinality is None or cardinality < best_cardinality:
            best, best_cardinality = col, cardinality
        if cardinality == 1:
            break

    return best or columns[0]


def _has_duplicates(rows: list[dict], column: str) -> bool:
    seen = set()
    for row in rows:
        key = str(row.get(column, ""))
        if key in seen:
            return True
        seen.add(key)
    return False


def _to_float_list(rows: list[dict], column: str) -> list[float]:
    values = []
    for row in rows:
        number = _to_float(row.get(column, ""))
        if number is not None:
            values.append(number)
    return values


def _group_series(
    rows: list[dict],
    x_col: str,
    y_cols: list[str],
    agg: str,
) -> tuple[list[str], list[tuple[str, list[float]]]]:
    """按 x 分桶，对每个 y 列做聚合；返回 (labels, [(列名, 值列表)])。"""
    buckets: "OrderedDict[str, list[dict]]" = OrderedDict()
    for row in rows:
        key = str(row.get(x_col, "")).strip()
        buckets.setdefault(key, []).append(row)

    labels = list(buckets.keys())
    series: list[tuple[str, list[float]]] = []

    for col in y_cols:
        values = []
        for label in labels:
            bucket = buckets[label]
            numbers = _to_float_list(bucket, col)
            if agg == "none":
                value = numbers[0] if numbers else 0.0
            elif agg == "count":
                value = float(len(bucket))
            elif not numbers:
                value = 0.0
            elif agg == "sum":
                value = sum(numbers)
            elif agg == "mean":
                value = statistics.fmean(numbers)
            elif agg == "max":
                value = max(numbers)
            else:
                value = min(numbers)
            values.append(round(value, 6))
        series.append((col, values))

    return labels, series


def _detect_numeric_columns(rows: list[dict], columns: list[str]) -> list[str]:
    numeric = []
    for col in columns:
        non_empty = [r.get(col, "").strip() for r in rows if str(r.get(col, "")).strip()]
        if not non_empty:
            continue
        if all(is_number(v) for v in non_empty):
            numeric.append(col)
    return numeric


