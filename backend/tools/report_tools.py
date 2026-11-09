"""交付工具：render_report / export_zip。

render_report 把若干段落与图表渲染成 HTML（或 Markdown）报告。
HTML 格式使用 Apache ECharts 5 渲染带动画的柱状图/折线图；调用方可以直接
传 `chart_data`，也可以传 `input_steps` 让工具从本轮统计 CSV 自动提取图表数据。
若调用方没有显式给出 `sections`，会从 journal 读取本轮真实产物自动生成章节。

export_zip 把产物打包成 zip，便于一次性下载。
"""

from __future__ import annotations

import base64
import json
import math
import posixpath
import zipfile
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

from .csv_utils import as_list, is_number, read_rows
from .errors import error_result, guard
from .journal import recent as journal_recent
from .journal import record as journal_record
from .registry import register_tool
from .sandbox import check_write_size, resolve, resolve_for_write, to_workspace_relative
from .text_utils import escape_xml, format_number, timestamp_slug

REPORT_FORMATS = ("html", "markdown")
TEMPLATES = ("default", "minimal")
CHART_TYPES = ("bar", "line")

MAX_SECTIONS = 20
MAX_TABLE_ROWS = 15
ECHARTS_VERSION = "5.5.1"
ECHARTS_CDN = (
    f"https://cdn.jsdelivr.net/npm/echarts@{ECHARTS_VERSION}/dist/echarts.min.js"
)
ECHARTS_FALLBACK_CDN = (
    f"https://unpkg.com/echarts@{ECHARTS_VERSION}/dist/echarts.min.js"
)

_DEFAULT_CSS = """
* { box-sizing: border-box; }
body {
  margin: 0; padding: 32px 20px 56px;
  background: #f5f7fa; color: #2e3a47;
  font: 15px/1.7 ui-sans-serif, -apple-system, "Segoe UI",
        "Microsoft YaHei", "PingFang SC", sans-serif;
}
.wrap { max-width: 880px; margin: 0 auto; }
h1 {
  margin: 0 0 6px; font-size: 26px; font-weight: 650; letter-spacing: .2px;
}
.meta { color: #7b8896; font-size: 12.5px; margin-bottom: 28px; }
section {
  background: #fff; border: 1px solid #e3e8ef; border-radius: 12px;
  padding: 20px 22px; margin-bottom: 16px;
}
h2 { margin: 0 0 10px; font-size: 17px; font-weight: 600; }
p  { margin: 0 0 12px; white-space: pre-wrap; }
table { border-collapse: collapse; width: 100%; font-size: 13px; margin-top: 4px; }
th, td { border: 1px solid #e3e8ef; padding: 7px 10px; text-align: left; }
th { background: #f7f9fc; font-weight: 600; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
figure { margin: 14px 0 2px; }
figure img { width: 100%; border: 1px solid #e3e8ef; border-radius: 10px; }
.echart {
  width: 100%; height: 420px; min-height: 320px; margin: 18px 0 4px;
  border: 1px solid #e3e8ef; border-radius: 12px; background: #fff;
}
footer { color: #98a4b3; font-size: 12px; text-align: center; margin-top: 30px; }
"""

_MINIMAL_CSS = """
body { font: 15px/1.7 sans-serif; color: #222; max-width: 820px; margin: 0 auto; padding: 28px 18px; }
h2 { margin-top: 26px; }
table { border-collapse: collapse; }
th, td { border: 1px solid #ddd; padding: 6px 9px; }
img { max-width: 100%; }
.echart { width: 100%; height: 420px; min-height: 320px; margin: 16px 0; }
"""


def _normalize_output_path(raw: str | None, default: str) -> str:
    """把输出路径收敛到 workspace/output/ 下。

    原因：A 的 `/api/artifacts/{sid}/{filename}` 只在
    `sessions/{sid}`、`output/{sid}`、`output/` 三个根下找文件。
    若工具把产物写到 `artifacts/`，前端就取不到。这里统一加 `output/` 前缀。
    """
    text = "" if raw is None else str(raw).strip()
    if not text:
        return default

    parts = [p for p in text.replace("\\", "/").split("/") if p and p not in (".", "..")]
    if not parts:
        return default
    if parts[0] != "output":
        parts = ["output"] + parts

    return "/".join(parts)


def _artifact_name(rel_path: str) -> str:
    """把 workspace 相对路径转成 artifact 根内相对路径（去掉 output/ 前缀）。"""
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    return "/".join(parts[1:]) if parts and parts[0] == "output" else "/".join(parts)


def _normalize_section(raw: Any) -> dict:
    if isinstance(raw, str):
        return {"heading": "", "body": raw, "chart_path": None}

    if not isinstance(raw, dict):
        return {"heading": "", "body": str(raw), "chart_path": None}

    chart = raw.get("chart_path") or raw.get("chart") or raw.get("image")
    return {
        "heading": str(raw.get("heading") or raw.get("title") or ""),
        "body": str(raw.get("body") or raw.get("text") or raw.get("content") or ""),
        "chart_path": str(chart) if chart else None,
        "chart_data": raw.get("chart_data") or raw.get("chart_values"),
        "chart_type": str(raw.get("chart_type") or "").strip().lower(),
        "chart_title": str(raw.get("chart_title") or "").strip(),
    }


def _csv_table(rel_path: str, max_rows: int = MAX_TABLE_ROWS) -> tuple[str, str]:
    """读取 CSV 并生成 (markdown 表格, html 表格)。读失败返回提示串。"""
    try:
        _, columns, rows, _ = read_rows(rel_path)
    except Exception as exc:
        return f"（无法读取 {rel_path}：{exc}）", f"<p>无法读取 {rel_path}</p>"

    if not rows:
        return "（空表）", "<p>空表</p>"

    shown = rows[:max_rows]

    def _is_num_col(col: str) -> bool:
        return all(
            str(row.get(col, "")).strip() == "" or is_number(str(row.get(col, "")))
            for row in shown
        )

    numeric_flags = {col: _is_num_col(col) for col in columns}

    md_lines = ["| " + " | ".join(columns) + " |", "|" + "|".join(["---"] * len(columns)) + "|"]
    for row in shown:
        cells = []
        for col in columns:
            raw_value = str(row.get(col, ""))
            cells.append(format_number(raw_value) if numeric_flags[col] else raw_value)
        md_lines.append("| " + " | ".join(cells) + " |")

    md = "\n".join(md_lines)
    if len(rows) > max_rows:
        md += f"\n\n（仅显示前 {max_rows} 行，共 {len(rows)} 行）"

    html_parts = ["<table>", "<thead><tr>"]
    for col in columns:
        cls = ' class="num"' if numeric_flags[col] else ""
        html_parts.append(f"<th{cls}>{escape_xml(col)}</th>")
    html_parts.append("</tr></thead><tbody>")
    for row in shown:
        html_parts.append("<tr>")
        for col in columns:
            raw_value = str(row.get(col, ""))
            text = format_number(raw_value) if numeric_flags[col] else raw_value
            cls = ' class="num"' if numeric_flags[col] else ""
            html_parts.append(f"<td{cls}>{escape_xml(text)}</td>")
        html_parts.append("</tr>")
    html_parts.append("</tbody></table>")
    if len(rows) > max_rows:
        html_parts.append(f"<p>仅显示前 {max_rows} 行，共 {len(rows)} 行</p>")

    return md, "".join(html_parts)


def _embed_image(rel_path: str, mime: str) -> str | None:
    """把图片产物转成 data URI；失败返回 None。"""
    try:
        target = resolve(rel_path)
        raw = target.read_bytes()
    except Exception:
        return None

    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _mime_of(rel_path: str) -> str:
    suffix = Path(rel_path).suffix.lower()
    return {
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
    }.get(suffix, "application/octet-stream")


def _chart_number(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(float(value)) else None
    text = str(value).strip()
    if not text or not is_number(text):
        return None
    number = float(text)
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _normalize_series(raw_series: Any, default_name: str = "数据") -> list[dict]:
    if raw_series is None:
        return []
    if isinstance(raw_series, dict):
        raw_series = [raw_series]
    if isinstance(raw_series, list) and raw_series and all(
        isinstance(item, dict) for item in raw_series
    ):
        normalized: list[dict] = []
        for index, item in enumerate(raw_series):
            values = item.get("data", item.get("values", []))
            if not isinstance(values, list):
                continue
            normalized.append(
                {
                    "name": str(item.get("name") or f"系列 {index + 1}"),
                    "data": [_chart_number(value) for value in values],
                }
            )
        return normalized

    values = raw_series if isinstance(raw_series, list) else [raw_series]
    return [
        {
            "name": default_name,
            "data": [_chart_number(value) for value in values],
        }
    ]


def _build_echarts_option(
    raw_data: Any,
    *,
    chart_type: str = "bar",
    chart_title: str = "",
) -> dict | None:
    """Build a safe ECharts option from model-provided JSON data."""

    if raw_data is None:
        return None

    if isinstance(raw_data, dict) and isinstance(raw_data.get("option"), dict):
        option = deepcopy(raw_data["option"])
        option["animation"] = True
        option["animationDuration"] = 1200
        option["animationEasing"] = "cubicOut"
        if chart_title:
            option.setdefault("title", {"text": str(chart_title)})
        return option

    if isinstance(raw_data, list):
        if raw_data and all(isinstance(item, dict) for item in raw_data):
            data: dict[str, Any] = {"rows": raw_data}
        elif raw_data and all(
            isinstance(item, (list, tuple)) and len(item) == 2 for item in raw_data
        ):
            data = {
                "categories": [item[0] for item in raw_data],
                "series": [item[1] for item in raw_data],
            }
        else:
            data = {"data": raw_data}
    elif isinstance(raw_data, dict):
        data = raw_data
    else:
        data = {"data": [raw_data]}

    selected_type = str(
        data.get("chart_type") or data.get("type") or chart_type or "bar"
    ).strip().lower()
    if selected_type not in CHART_TYPES:
        selected_type = "bar"

    categories = (
        data.get("categories")
        or data.get("labels")
        or data.get("x")
        or data.get("x_axis")
    )
    if isinstance(categories, dict):
        categories = categories.get("data")

    rows = data.get("rows")
    if isinstance(rows, list) and rows and all(isinstance(row, dict) for row in rows):
        x_field = (
            data.get("x_field")
            or data.get("category_field")
            or data.get("label_field")
        )
        if not x_field:
            x_field = next(
                (
                    key
                    for key in rows[0]
                    if any(_chart_number(row.get(key)) is None for row in rows)
                ),
                next(iter(rows[0])),
            )
        categories = [row.get(x_field, "") for row in rows]
        if not data.get("series"):
            y_fields = data.get("y_fields") or data.get("value_fields")
            if isinstance(y_fields, str):
                y_fields = [y_fields]
            if not y_fields:
                y_fields = [
                    key
                    for key in rows[0]
                    if key != x_field
                    and any(_chart_number(row.get(key)) is not None for row in rows)
                ]
            data = {
                **data,
                "series": [
                    {
                        "name": str(field),
                        "data": [row.get(field) for row in rows],
                    }
                    for field in (y_fields or [])
                ],
            }

    raw_series = data.get("series")
    if raw_series is None and data.get("data") is not None:
        raw_series = data.get("data")
    if raw_series is None and data.get("values") is not None:
        raw_series = data.get("values")

    series = _normalize_series(raw_series, str(data.get("name") or "数据"))
    series = [item for item in series if any(value is not None for value in item["data"])]
    if not series:
        return None

    if not isinstance(categories, list) or not categories:
        longest = max(len(item["data"]) for item in series)
        categories = [str(index + 1) for index in range(longest)]

    chart_series: list[dict] = []
    for item in series:
        chart_item = {
            "name": item["name"],
            "type": selected_type,
            "data": item["data"],
            "emphasis": {"focus": "series"},
        }
        if selected_type == "line":
            chart_item.update(
                {
                    "smooth": True,
                    "symbol": "circle",
                    "symbolSize": 8,
                    "lineStyle": {"width": 3},
                    "areaStyle": {"opacity": 0.1},
                }
            )
        else:
            chart_item.update(
                {"barMaxWidth": 54, "itemStyle": {"borderRadius": [5, 5, 0, 0]}}
            )
        chart_series.append(chart_item)

    option: dict[str, Any] = {
        "animation": True,
        "animationDuration": 1200,
        "animationEasing": "cubicOut",
        "color": ["#4f8cff", "#45d6a8", "#ffb454", "#ff6b8a", "#9b7bff"],
        "aria": {"enabled": True},
        "tooltip": {"trigger": "axis"},
        "grid": {
            "left": 52,
            "right": 24,
            "top": 56,
            "bottom": 48,
            "containLabel": True,
        },
        "legend": {"show": len(chart_series) > 1, "top": 8},
        "xAxis": {
            "type": "category",
            "data": [str(item) for item in categories],
            "axisTick": {"alignWithLabel": True},
        },
        "yAxis": {"type": "value"},
        "series": chart_series,
    }
    if chart_title:
        option["title"] = {
            "text": str(chart_title),
            "left": "center",
            "top": 0,
            "textStyle": {"fontSize": 16, "fontWeight": 600},
        }
    return option


def _echarts_option_from_csv(
    rel_path: str,
    *,
    chart_type: str = "bar",
    chart_title: str = "",
) -> dict | None:
    try:
        _, columns, rows, _ = read_rows(rel_path)
    except Exception:
        return None
    if not rows or not columns:
        return None

    shown_rows = rows[:MAX_TABLE_ROWS]
    numeric_columns = [
        column
        for column in columns
        if any(_chart_number(row.get(column)) is not None for row in shown_rows)
    ]
    if not numeric_columns:
        return None

    category_column = next(
        (column for column in columns if column not in numeric_columns),
        columns[0],
    )
    categories = [
        row.get(category_column, str(index + 1))
        for index, row in enumerate(shown_rows)
    ]
    series = [
        {"name": column, "data": [row.get(column) for row in shown_rows]}
        for column in numeric_columns
    ]
    return _build_echarts_option(
        {
            "chart_type": chart_type,
            "categories": categories,
            "series": series,
        },
        chart_type=chart_type,
        chart_title=chart_title,
    )


def _json_for_script(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return (
        text.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _render_echarts_scripts(specs: list[dict]) -> str:
    if not specs:
        return ""
    template = """
<script src="__CDN__"></script>
<script>
(() => {
  const specs = __SPECS__;
  let initialized = false;
  const charts = [];
  function renderCharts() {
    if (initialized || !window.echarts) return;
    initialized = true;
    specs.forEach((spec, index) => {
      const element = document.getElementById(spec.id);
      if (!element) return;
      const chart = window.echarts.init(element, null, { renderer: "canvas" });
      const option = JSON.parse(JSON.stringify(spec.option));
      option.animationDelay = (idx) => idx * 60 + index * 120;
      chart.setOption(option);
      charts.push(chart);
    });
    window.addEventListener("resize", () => charts.forEach((chart) => chart.resize()));
  }
  function loadFallback() {
    const script = document.createElement("script");
    script.src = "__FALLBACK__";
    script.onload = renderCharts;
    script.onerror = () => {
      document.querySelectorAll(".echart").forEach((element) => {
        element.textContent = "图表库加载失败，请检查网络后刷新。";
      });
    };
    document.head.appendChild(script);
  }
  if (window.echarts) renderCharts();
  else loadFallback();
})();
</script>
"""
    return (
        template.replace("__CDN__", ECHARTS_CDN)
        .replace("__FALLBACK__", ECHARTS_FALLBACK_CDN)
        .replace("__SPECS__", _json_for_script(specs))
    )


def _auto_sections(
    input_steps: list[str],
    max_sections: int,
    *,
    chart_type: str = "bar",
    chart_title: str = "",
) -> list[dict]:
    """从 journal 里取最近若干条产物，生成报告章节。"""
    limit = max(1, min(len(input_steps) or 3, MAX_SECTIONS))

    entries: list[dict] = []
    seen: set[str] = set()
    for entry in journal_recent(limit=limit + 5):
        outputs = [o for o in entry.get("outputs", []) if o not in seen]
        if not outputs:
            continue
        for item in outputs:
            seen.add(item)
        entries.append(entry)
        if len(entries) >= limit:
            break

    if not entries:
        return []

    sections: list[dict] = []
    for entry in entries:
        outputs = entry.get("outputs", [])
        tool = entry.get("tool", "")
        body_md_parts: list[str] = []
        body_html_parts: list[str] = []
        chart_path: str | None = None
        echarts_options: list[dict] = []

        for output in outputs:
            mime = _mime_of(output)
            if mime.startswith("image/"):
                chart_path = _artifact_name(output)
                if mime == "image/svg+xml":
                    # SVG 直接内联文本，无需 base64，浏览器可直接渲染
                    try:
                        body_html_parts.append(resolve(output).read_text(encoding="utf-8"))
                    except Exception:
                        data_uri = _embed_image(output, mime)
                        if data_uri:
                            body_html_parts.append(f'<img src="{data_uri}" alt="{escape_xml(tool)}"/>')
                else:
                    data_uri = _embed_image(output, mime)
                    if data_uri:
                        body_html_parts.append(f'<img src="{data_uri}" alt="{escape_xml(tool)}"/>')
                body_md_parts.append(f"![{tool}]({chart_path})")
            elif output.lower().endswith(".csv"):
                md_table, html_table = _csv_table(output)
                body_md_parts.append(md_table)
                body_html_parts.append(html_table)
                if not echarts_options:
                    chart_option = _echarts_option_from_csv(
                        output,
                        chart_type=chart_type,
                        chart_title=chart_title,
                    )
                    if chart_option:
                        echarts_options.append(chart_option)

        if not body_md_parts:
            body_md_parts.append("（该步骤未产出可展示的文件）")
            body_html_parts.append("<p>该步骤未产出可展示的文件</p>")

        sections.append(
            {
                "heading": f"{tool} · {entry.get('note', '')}".strip(" ·"),
                "body_md": "\n\n".join(body_md_parts),
                "body_html": "".join(body_html_parts),
                "chart_path": chart_path,
                "echarts_options": echarts_options,
            }
        )

    return sections


def _render_markdown(title: str, sections: list[dict]) -> str:
    parts = [f"# {title}", ""]
    parts.append(f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    parts.append("")

    for section in sections:
        heading = section.get("heading") or "章节"
        parts.append(f"## {heading}")
        parts.append("")
        parts.append(section.get("body_md", ""))
        if section.get("echarts_options"):
            parts.append("")
            parts.append("> 交互式 ECharts 图表仅在 HTML 格式报告中渲染。")
        parts.append("")

    return "\n".join(parts).rstrip() + "\n"


def _render_html(title: str, sections: list[dict], template: str) -> str:
    css = _DEFAULT_CSS if template != "minimal" else _MINIMAL_CSS

    body_parts: list[str] = []
    chart_specs: list[dict] = []
    for section in sections:
        heading = section.get("heading")
        body = section.get("body_html", "")
        body_parts.append("<section>")
        if heading:
            body_parts.append(f"<h2>{escape_xml(heading)}</h2>")
        body_parts.append(body)
        for option in section.get("echarts_options", []):
            chart_id = f"mwb-echart-{len(chart_specs)}"
            body_parts.append(
                f'<div class="echart" id="{chart_id}" '
                'role="img" aria-label="交互式数据图表"></div>'
            )
            chart_specs.append({"id": chart_id, "option": option})
        body_parts.append("</section>")

    chart_scripts = _render_echarts_scripts(chart_specs)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n'
        '<meta charset="utf-8"/>\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1"/>\n'
        f"<title>{escape_xml(title)}</title>\n"
        f"<style>{css}</style>\n"
        "</head>\n<body>\n<div class=\"wrap\">\n"
        f"<h1>{escape_xml(title)}</h1>\n"
        f'<div class="meta">生成时间 {escape_xml(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))}'
        f' · 共 {len(sections)} 个章节</div>\n'
        + "\n".join(body_parts)
        + "\n<footer>MiniWorkBuddy 自动生成</footer>\n"
        "</div>\n"
        + chart_scripts
        + "\n</body>\n</html>\n"
    )


@register_tool(
    "render_report",
    description=(
        "把若干段落与图表渲染成交互式 HTML 或 Markdown 报告。"
        "图表报告应传 chart_type 和 chart_data，工具会用 ECharts 生成带动画的柱状图或折线图。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "报告标题", "default": ""},
            "content": {
                "type": "string",
                "description": "成品正文。纯文本生成任务必须在此写入完整内容；HTML 输出会安全渲染到 body",
            },
            "sections": {
                "type": "array",
                "items": {"type": "object"},
                "description": (
                    "章节数组，元素可包含 heading、body、chart_path、"
                    "chart_type、chart_data、chart_title"
                ),
            },
            "input_steps": {
                "type": ["array", "string"],
                "items": {"type": "string"},
                "description": "引用的上游步骤 id（A 的 Mock 计划使用）；未提供 sections 时据此从产物生成章节",
            },
            "output_path": {"type": "string", "description": "输出路径，默认 output/report_<时间戳>.html"},
            "output": {"type": "string", "description": "output_path 的别名（A 的 Mock 计划使用）"},
            "template": {"type": "string", "enum": list(TEMPLATES), "description": "模板：default / minimal", "default": "default"},
            "include_charts": {"type": "boolean", "description": "是否渲染图表，默认 true", "default": True},
            "chart_type": {
                "type": "string",
                "enum": list(CHART_TYPES),
                "description": "交互图表类型：bar 柱状图 / line 折线图",
                "default": "bar",
            },
            "chart_title": {"type": "string", "description": "交互图表标题", "default": ""},
            "chart_data": {
                "type": ["object", "array"],
                "description": (
                    "ECharts 数据 JSON。推荐结构："
                    "{categories:[...], series:[{name:'销售额', data:[...]}], type:'bar'}；"
                    "也支持 rows 数组、values 数组或完整 option 对象"
                ),
            },
            "format": {"type": "string", "enum": list(REPORT_FORMATS), "description": "输出格式：html / markdown，默认 html", "default": "html"},
        },
        "required": [],
    },
)
@guard
def render_report(
    title: str = "",
    content: str = "",
    sections: list[dict] | None = None,
    input_steps: list[str] | str | None = None,
    output_path: str | None = None,
    output: str | None = None,
    template: str = "default",
    include_charts: bool = True,
    chart_type: str = "bar",
    chart_title: str = "",
    chart_data: dict | list | None = None,
    format: str = "html",
) -> dict:
    # ---------- 参数归一化 ----------
    fmt = str(format or "html").strip().lower()
    if fmt not in REPORT_FORMATS:
        return error_result("INVALID_ARGS", f"format 必须是 {list(REPORT_FORMATS)} 之一", {"format": format})

    tpl = str(template or "default").strip().lower()
    if tpl not in TEMPLATES:
        return error_result("INVALID_ARGS", f"template 必须是 {list(TEMPLATES)} 之一", {"template": template})

    selected_chart_type = str(chart_type or "bar").strip().lower()
    if selected_chart_type not in CHART_TYPES:
        return error_result(
            "INVALID_ARGS",
            f"chart_type 必须是 {list(CHART_TYPES)} 之一",
            {"chart_type": chart_type},
        )

    report_title = str(title or "").strip() or "执行报告"
    if len(report_title) > 200:
        report_title = report_title[:200] + "…"

    # ---------- 章节构建 ----------
    normalized: list[dict] = []
    content_text = str(content or "").strip()
    section_inputs = list(sections or [])
    if content_text:
        # Preserve the model-generated deliverable as the first report section.
        section_inputs.insert(
            0,
            {
                "heading": "",
                "body": content_text,
                "chart_type": selected_chart_type,
                "chart_title": chart_title,
                "chart_data": chart_data,
            },
        )
    elif chart_data is not None:
        section_inputs.insert(
            0,
            {
                "heading": str(chart_title or "数据可视化").strip(),
                "chart_type": selected_chart_type,
                "chart_title": chart_title,
                "chart_data": chart_data,
            },
        )

    for raw in section_inputs:
        item = _normalize_section(raw)
        heading = item["heading"]
        body = item["body"]
        chart = item["chart_path"]
        item_chart_type = item["chart_type"] or selected_chart_type
        echarts_options: list[dict] = []
        if include_charts and item["chart_data"] is not None:
            chart_option = _build_echarts_option(
                item["chart_data"],
                chart_type=item_chart_type,
                chart_title=item["chart_title"] or chart_title,
            )
            if chart_option:
                echarts_options.append(chart_option)

        table_md, table_html = "", ""
        if include_charts and chart:
            mime = _mime_of(chart)
            if mime.startswith("image/"):
                if mime == "image/svg+xml":
                    try:
                        table_html = resolve(chart).read_text(encoding="utf-8")
                    except Exception:
                        table_html = f'<img src="{escape_xml(chart)}" alt="{escape_xml(heading)}"/>'
                else:
                    data_uri = _embed_image(chart, mime)
                    table_html = f'<img src="{data_uri or escape_xml(chart)}" alt="{escape_xml(heading)}"/>'
                table_md = f"![{heading}]({chart})"
            elif chart.lower().endswith(".csv"):
                table_md, table_html = _csv_table(chart)

        body_md = body
        if table_md:
            body_md = (body_md + "\n\n" + table_md).strip()

        normalized.append(
            {
                "heading": heading,
                "body_md": body_md,
                "body_html": escape_xml(body).replace("\n", "<br/>") + table_html,
                "chart_path": chart,
                "echarts_options": echarts_options,
            }
        )

    auto = False
    if not normalized:
        normalized = _auto_sections(
            as_list(input_steps),
            MAX_SECTIONS,
            chart_type=selected_chart_type,
            chart_title=chart_title,
        )
        auto = bool(normalized)

    if not normalized:
        normalized = [
            {
                "heading": "说明",
                "body_md": "未收到任何章节内容，且本轮尚未产生可展示的产物。",
                "body_html": "<p>未收到任何章节内容，且本轮尚未产生可展示的产物。</p>",
                "chart_path": None,
                "echarts_options": [],
            }
        ]

    chart_count = sum(len(section.get("echarts_options", [])) for section in normalized)
    if fmt == "markdown" and chart_count:
        return error_result(
            "INVALID_ARGS",
            "ECharts 动态图表仅支持 HTML；请设置 format=html",
            {"chart_count": chart_count},
        )

    # ---------- 渲染 ----------
    if fmt == "markdown":
        content = _render_markdown(report_title, normalized)
        ext = ".md"
        mime = "text/markdown"
    else:
        content = _render_html(report_title, normalized, tpl)
        ext = ".html"
        mime = "text/html"

    rel_output = _normalize_output_path(output_path or output, f"output/report_{timestamp_slug()}{ext}")

    target = resolve_for_write(rel_output)
    target.parent.mkdir(parents=True, exist_ok=True)
    check_write_size(content)
    target.write_text(content, encoding="utf-8")
    size = target.stat().st_size

    journal_record(
        "render_report",
        outputs=[target],
        note=f"format={fmt}, sections={len(normalized)}, charts={chart_count}",
    )

    return {
        "ok": True,
        "data": {
            "title": report_title,
            "output_path": to_workspace_relative(target),
            "format": fmt,
            "template": tpl,
            "sections_count": len(normalized),
            "charts_count": chart_count,
            "content_chars": len(content_text),
            "auto_generated": auto,
            "size": size,
            "mime": mime,
            "artifact": {
                "name": _artifact_name(to_workspace_relative(target)),
                "path": to_workspace_relative(target),
                "mime": mime,
                "size": size,
            },
        },
    }


@register_tool(
    "export_zip",
    description="把若干产物文件打包成 zip，便于一次性下载。",
    parameters={
        "type": "object",
        "properties": {
            "files": {
                "type": ["array", "string"],
                "items": {"type": "string"},
                "description": "待打包文件，相对 workspace 根目录；省略时自动收集本轮产物",
            },
            "output_path": {"type": "string", "description": "输出 zip，默认 output/bundle_<时间戳>.zip"},
            "base_dir": {"type": "string", "description": "zip 内的前缀目录，默认空", "default": ""},
        },
        "required": [],
    },
)
@guard
def export_zip(
    files: list[str] | str | None = None,
    output_path: str | None = None,
    base_dir: str = "",
) -> dict:
    requested = as_list(files)

    # 未提供清单时，自动收集 journal 里最近一轮的产物
    if not requested:
        for entry in journal_recent(limit=10):
            for item in entry.get("outputs", []):
                if item not in requested:
                    requested.append(item)

    if not requested:
        return error_result(
            "INVALID_ARGS",
            "没有可打包的文件：既未给出 files，journal 中也没有本轮产物",
            {},
        )

    prefix = str(base_dir or "").strip().strip("/\\")

    entries: list[str] = []
    skipped: list[dict] = []

    for raw in requested:
        try:
            source = resolve(raw)
        except Exception as exc:
            skipped.append({"file": raw, "reason": str(exc)})
            continue

        if not source.is_file():
            skipped.append({"file": raw, "reason": "文件不存在或不是普通文件"})
            continue

        arcname = to_workspace_relative(source)
        if prefix:
            arcname = posixpath.join(prefix, arcname)
        entries.append((source, arcname))

    if not entries:
        return error_result("INVALID_ARGS", "所有待打包文件均不可用", {"skipped": skipped})

    rel_output = _normalize_output_path(output_path, f"output/bundle_{timestamp_slug()}.zip")
    if not rel_output.lower().endswith(".zip"):
        rel_output += ".zip"

    target = resolve_for_write(rel_output)
    target.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for source, arcname in entries:
            zf.write(source, arcname)

    size = target.stat().st_size

    journal_record(
        "export_zip",
        outputs=[target],
        note=f"files={len(entries)}",
    )

    return {
        "ok": True,
        "data": {
            "output_path": to_workspace_relative(target),
            "file_count": len(entries),
            "size": size,
            "mime": "application/zip",
            "entries": [arcname for _, arcname in entries],
            "skipped": skipped,
            "artifact": {
                "name": _artifact_name(to_workspace_relative(target)),
                "path": to_workspace_relative(target),
                "mime": "application/zip",
                "size": size,
            },
        },
    }
