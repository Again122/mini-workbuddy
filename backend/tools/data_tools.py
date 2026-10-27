"""数据工具：compute_stats / clean_data。

compute_stats 是本项目**唯一**的统计 / 摘要工具（原 summarize_data 已废弃，
其分组聚合能力并入本工具的 group_by / agg / top_n 参数）。

clean_data 负责常规清洗，输出新 CSV 产物。

两个工具都会把产出写进 workspace/output/，并登记到 journal，
使下游的 make_chart / render_report 能通过 `input_step` 引用拿到真实数据。
"""

from __future__ import annotations

import csv
import statistics
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any

from .csv_utils import as_list, is_number, read_rows, resolve_column
from .errors import ToolInputError, error_result, guard
from .journal import record as journal_record
from .journal import resolve_input
from .registry import register_tool
from .sandbox import (
    MAX_READ_BYTES,
    WORKSPACE_ROOT,
    check_write_size,
    resolve,
    resolve_for_write,
    to_workspace_relative,
)

ALL_METRICS = (
    "count",
    "sum",
    "mean",
    "median",
    "std",
    "min",
    "max",
    "p25",
    "p75",
)

AGG_FUNCS = ("sum", "mean", "count", "max", "min")

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%Y年%m月%d日",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
)

_MISSING_MARKERS = {"", "na", "n/a", "null", "none", "nan", "-", "--"}


def is_missing(value: Any) -> bool:
    """判断一个单元格是否算缺失。"""
    if value is None:
        return True
    text = str(value).strip()
    return text.lower() in _MISSING_MARKERS


def _percentile(sorted_values: list[float], q: float) -> float:
    """线性插值分位数，q ∈ [0, 1]。与 numpy 默认口径一致。"""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]

    pos = (len(sorted_values) - 1) * q
    lower = int(pos)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = pos - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def _numeric_values(rows: list[dict], column: str) -> list[float]:
    values = []
    for row in rows:
        raw = row.get(column, "")
        if is_number(raw):
            values.append(float(raw))
    return values


def _compute_metrics(values: list[float], metrics: tuple[str, ...]) -> dict:
    ordered = sorted(values)
    result: dict[str, float] = {}

    for metric in metrics:
        if metric == "count":
            result["count"] = len(values)
        elif metric == "sum":
            result["sum"] = sum(values)
        elif metric == "mean":
            result["mean"] = statistics.fmean(values) if values else 0.0
        elif metric == "median":
            result["median"] = statistics.median(values) if values else 0.0
        elif metric == "std":
            result["std"] = statistics.stdev(values) if len(values) > 1 else 0.0
        elif metric == "min":
            result["min"] = min(values) if values else 0.0
        elif metric == "max":
            result["max"] = max(values) if values else 0.0
        elif metric == "p25":
            result["p25"] = _percentile(ordered, 0.25)
        elif metric == "p75":
            result["p75"] = _percentile(ordered, 0.75)

    return {m: round(result[m], 6) for m in ALL_METRICS if m in result}


def _aggregate(values: list[float], agg: str) -> float:
    if not values:
        return 0.0
    if agg == "sum":
        return sum(values)
    if agg == "mean":
        return statistics.fmean(values)
    if agg == "count":
        return float(len(values))
    if agg == "max":
        return max(values)
    return min(values)


def _auto_input_path() -> str:
    """在未显式给出 input_path 时，自动挑一个 CSV。

    优先级：output/ 下最新的 CSV → data/sales.csv → workspace 下任意 CSV
    """
    output_dir = WORKSPACE_ROOT / "output"

    if output_dir.is_dir():
        candidates = [
            (item.stat().st_mtime, item)
            for item in output_dir.rglob("*.csv")
            if item.is_file()
        ]
        if candidates:
            candidates.sort(key=lambda pair: pair[0], reverse=True)
            return to_workspace_relative(candidates[0][1])

    preferred = WORKSPACE_ROOT / "data" / "sales.csv"
    if preferred.is_file():
        return "data/sales.csv"

    for item in sorted(WORKSPACE_ROOT.rglob("*.csv")):
        if item.is_file():
            return to_workspace_relative(item)

    return ""


def _detect_numeric_columns(rows: list[dict], columns: list[str]) -> list[str]:
    """列里至少有一个非空数值，且所有非空值都能解析为数值，才算数值列。"""
    numeric = []
    for col in columns:
        non_empty = [r.get(col, "").strip() for r in rows if str(r.get(col, "")).strip()]
        if not non_empty:
            continue
        if all(is_number(v) for v in non_empty):
            numeric.append(col)
    return numeric


def _timestamp_slug() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _write_csv(rel_path: str, columns: list[str], rows: list[dict]) -> tuple[Path, int]:
    """写出 CSV，返回 (绝对路径, 文件大小)。"""
    target = resolve_for_write(rel_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    with target.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([row.get(col, "") for col in columns])

    return target, target.stat().st_size


def _normalize_name(name: str) -> str:
    """列名归一化：小写 + 空白转下划线 + 折叠重复下划线。"""
    cleaned = "".join(
        ch if ch.isalnum() else "_" for ch in str(name).strip().lower()
    )
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    return cleaned.strip("_")


def _parse_date(raw: str) -> str | None:
    """尝试把日期字符串解析成 YYYY-MM-DD；失败返回 None。"""
    text = str(raw).strip()
    if not text:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


@register_tool(
    "compute_stats",
    description="对 CSV 的数值列做统计；传入 group_by 时按维度分组聚合并生成摘要。",
    parameters={
        "type": "object",
        "properties": {
            "input_path": {
                "type": "string",
                "description": "输入 CSV 路径，相对 workspace 根目录；省略时自动解析上游产物",
            },
            "input_step": {
                "type": "string",
                "description": "上游步骤 id（如 step-1）；未给 input_path 时用于解析输入",
            },
            "columns": {"type": "array", "items": {"type": "string"}, "description": "统计目标列，留空表示全部数值列"},
            "metrics": {
                "type": "array",
                "items": {"type": "string", "enum": list(ALL_METRICS)},
                "description": "需要的统计指标，留空表示全部",
            },
            "group_by": {"type": "array", "items": {"type": "string"}, "description": "分组维度，如 ['product']，留空表示不分组"},
            "agg": {"type": "string", "enum": list(AGG_FUNCS), "description": "分组聚合方式，默认 sum", "default": "sum"},
            "top_n": {"type": "integer", "description": "返回前 N 个分组，1-50，默认 5", "default": 5, "minimum": 1, "maximum": 50},
            "sort_by": {"type": "string", "description": "排序列，默认第一个统计列"},
            "descending": {"type": "boolean", "description": "是否降序，默认 true", "default": True},
            "metric": {
                "type": ["string", "array"],
                "items": {"type": "string"},
                "description": "想重点看的数值列（columns 的简写形式）；列名不存在时自动忽略",
            },
            "save_output": {
                "type": "boolean",
                "description": "是否把分组结果写成 CSV 产物，供 make_chart 消费，默认 true",
                "default": True,
            },
        },
        "required": [],
    },
)
@guard
def compute_stats(
    input_path: str | None = None,
    input_step: str | None = None,
    columns: list[str] | str | None = None,
    metrics: list[str] | str | None = None,
    group_by: list[str] | str | None = None,
    agg: str = "sum",
    top_n: int = 5,
    sort_by: str | None = None,
    descending: bool = True,
    metric: str | list[str] | None = None,
    save_output: bool = True,
) -> dict:
    # 输入解析：显式 input_path > input_step（journal）> 自动扫描
    if isinstance(input_path, str) and input_path.strip():
        resolved_path, source, journal_id = input_path.strip(), "explicit", None
    else:
        resolved_path, source, journal_id = resolve_input(None, input_step, suffix=".csv")

    if not resolved_path:
        return error_result(
            "INVALID_ARGS",
            "缺少 input_path，且 workspace 下未找到可自动使用的 CSV",
            {"workspace": str(WORKSPACE_ROOT)},
        )

    if agg not in AGG_FUNCS:
        return error_result("INVALID_ARGS", f"agg 必须是 {AGG_FUNCS} 之一", {"agg": agg})
    if not isinstance(top_n, int) or not 1 <= top_n <= 50:
        return error_result("INVALID_ARGS", "top_n 必须是 1-50 的整数", {"top_n": top_n})

    # 归一化为列表：容忍 LLM / Mock 传字符串或单值
    columns = as_list(columns)
    group_by = as_list(group_by)
    metric_list = as_list(metric)
    metrics_list = None if metrics is None else as_list(metrics)

    if metrics_list is None:
        chosen = ALL_METRICS
    else:
        unknown = [m for m in metrics_list if m not in ALL_METRICS]
        if unknown:
            return error_result(
                "INVALID_ARGS", f"未知统计指标：{unknown}", {"allowed": list(ALL_METRICS)}
            )
        chosen = tuple(m for m in ALL_METRICS if m in metrics_list)

    target, all_columns, rows, _ = read_rows(resolved_path)

    if not rows:
        return error_result("PARSE_ERROR", f"CSV 没有数据行：{resolved_path}", {"path": resolved_path})

    missing = [c for c in (columns or []) + (group_by or []) if c not in all_columns]
    if missing:
        return error_result(
            "INVALID_ARGS", f"列不存在：{missing}", {"available": all_columns}
        )

    if columns:
        numeric = list(columns)
    elif metric_list:
        # metric 是「想看哪一列」的提示：逐项走列名解析（含别名 + 前后缀模糊匹配），
        # 全部对不上时才退化为自动探测数值列，不报错。
        matched = [
            resolved
            for resolved in (resolve_column(item, all_columns) for item in metric_list)
            if resolved
        ]
        numeric = matched or _detect_numeric_columns(rows, all_columns)
    else:
        numeric = _detect_numeric_columns(rows, all_columns)

    if not numeric:
        return error_result(
            "INVALID_ARGS", "未找到可统计的数值列", {"available": all_columns}
        )

    if sort_by and sort_by not in numeric:
        return error_result(
            "INVALID_ARGS", f"sort_by 必须是数值列之一：{sort_by}", {"numeric": numeric}
        )

    overall = {
        col: _compute_metrics(_numeric_values(rows, col), chosen) for col in numeric
    }

    groups: list[dict] = []
    highlights: list[str] = []

    if group_by:
        buckets: "OrderedDict[tuple, list[dict]]" = OrderedDict()
        for row in rows:
            key = tuple(str(row.get(g, "")) for g in group_by)
            buckets.setdefault(key, []).append(row)

        for key, bucket in buckets.items():
            groups.append(
                {
                    "key": dict(zip(group_by, key)),
                    "count": len(bucket),
                    "metrics": {
                        col: round(_aggregate(_numeric_values(bucket, col), agg), 6)
                        for col in numeric
                    },
                }
            )

        sort_key = sort_by or numeric[0]
        groups.sort(key=lambda g: g["metrics"].get(sort_key, 0.0), reverse=descending)
        groups = groups[:top_n]

        if groups:
            top = groups[0]
            label = ", ".join(f"{k}={v}" for k, v in top["key"].items())
            highlights.append(f"{label} 的 {sort_key} 最高：{top['metrics'].get(sort_key)}")
            highlights.append(f"总计 {len(buckets)} 个分组，覆盖 {len(rows)} 行")

    artifact = None
    if save_output:
        # 分组时导出分组表，便于图表直接消费；未分组时导出整体统计表
        if group_by:
            out_columns = list(group_by) + [f"{c}_{agg}" for c in numeric]
            out_rows = []
            for group in groups:
                row = dict(group["key"])
                for col in numeric:
                    row[f"{col}_{agg}"] = group["metrics"].get(col, 0.0)
                out_rows.append(row)
        else:
            out_columns = ["column"] + list(chosen)
            out_rows = [
                dict({"column": col}, **overall[col]) for col in numeric
            ]

        rel_output = f"output/stats_{_timestamp_slug()}.csv"
        out_target, out_size = _write_csv(rel_output, out_columns, out_rows)
        artifact = {
            "name": out_target.name,
            "path": to_workspace_relative(out_target),
            "mime": "text/csv",
            "size": out_size,
        }
        journal_record(
            "compute_stats",
            outputs=[out_target],
            inputs=[target],
            note=f"agg={agg}, group_by={group_by or []}",
        )

    return {
        "ok": True,
        "data": {
            "input_path": to_workspace_relative(target),
            "resolved_from": source,
            "journal_id": journal_id,
            "row_count": len(rows),
            "group_by": group_by or [],
            "agg": agg if group_by else None,
            "overall": overall,
            "groups": groups,
            "highlights": highlights,
            "artifact": artifact,
        },
    }


@register_tool(
    "clean_data",
    description="对 CSV 执行常规清洗（去重、空值处理、列名归一化、日期解析），输出新 CSV 产物。",
    parameters={
        "type": "object",
        "properties": {
            "input_path": {"type": "string", "description": "输入 CSV，相对 workspace 根目录；省略时自动解析上游产物"},
            "input_step": {"type": "string", "description": "上游步骤 id（A 的 Mock 计划使用）；未给 input_path 时用于解析输入"},
            "output_path": {"type": "string", "description": "输出 CSV，默认 output/clean_<原名>.csv"},
            "drop_duplicates": {"type": "boolean", "description": "删除完全重复行，默认 true", "default": True},
            "deduplicate": {"type": "boolean", "description": "drop_duplicates 的别名，二者任一为 true 即去重"},
            "dropna": {"type": "boolean", "description": "删除含空值的行，默认 false", "default": False},
            "fillna": {"type": ["string", "number", "null"], "description": "空值填充值；null 表示不填充", "default": None},
            "normalize_columns": {"type": "boolean", "description": "列名转小写、空格转下划线，默认 true", "default": True},
            "strip_whitespace": {"type": "boolean", "description": "去除单元格首尾空白，默认 true", "default": True},
            "parse_dates": {"type": "array", "items": {"type": "string"}, "description": "需要解析为日期的列名，默认 []"},
        },
        "required": [],
    },
)
@guard
def clean_data(
    input_path: str | None = None,
    input_step: str | None = None,
    output_path: str | None = None,
    drop_duplicates: bool = True,
    deduplicate: bool | None = None,
    dropna: bool = False,
    fillna: Any = None,
    normalize_columns: bool = True,
    strip_whitespace: bool = True,
    parse_dates: list[str] | str | None = None,
) -> dict:
    # 输入解析：显式 input_path > input_step（journal）> 自动扫描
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

    target, all_columns, rows, _ = read_rows(resolved_path)

    if not rows:
        return error_result("PARSE_ERROR", f"CSV 没有数据行：{resolved_path}", {"path": resolved_path})

    operations: list[str] = []
    changes: dict[str, Any] = {}

    # 1) 列名归一化
    columns = list(all_columns)
    if normalize_columns:
        renamed = {}
        new_columns = []
        used: set[str] = set()
        for col in columns:
            candidate = _normalize_name(col) or "column"
            base = candidate
            index = 2
            while candidate in used:
                candidate = f"{base}_{index}"
                index += 1
            used.add(candidate)
            new_columns.append(candidate)
            if candidate != col:
                renamed[col] = candidate

        if renamed:
            remapped = []
            for row in rows:
                remapped.append(
                    {new: row.get(old, "") for old, new in zip(columns, new_columns)}
                )
            rows = remapped
            columns = new_columns
            changes["renamed_columns"] = renamed
        operations.append("normalize_columns")

    # 2) 去除首尾空白
    if strip_whitespace:
        rows = [
            {col: (val.strip() if isinstance(val, str) else val) for col, val in row.items()}
            for row in rows
        ]
        operations.append("strip_whitespace")

    rows_in = len(rows)

    # 3) 去重
    dedup = bool(drop_duplicates) or bool(deduplicate)
    if dedup:
        seen_rows: set[tuple] = set()
        unique_rows = []
        for row in rows:
            key = tuple(str(row.get(col, "")) for col in columns)
            if key in seen_rows:
                continue
            seen_rows.add(key)
            unique_rows.append(row)
        changes["dropped_duplicates"] = len(rows) - len(unique_rows)
        rows = unique_rows
        operations.append("drop_duplicates")

    # 4) 删除含空值的行
    dropped_na = 0
    if dropna:
        kept = [row for row in rows if not any(is_missing(row.get(col)) for col in columns)]
        dropped_na = len(rows) - len(kept)
        rows = kept
        operations.append("dropna")

    # 5) 空值填充
    filled = 0
    if fillna is not None:
        for row in rows:
            for col in columns:
                if is_missing(row.get(col)):
                    row[col] = fillna
                    filled += 1
        operations.append("fillna")

    changes["dropped_na"] = dropped_na
    changes["filled_values"] = filled

    # 6) 日期解析
    date_columns = as_list(parse_dates)
    parsed_dates = []
    if date_columns:
        unknown = [c for c in date_columns if c not in columns]
        if unknown:
            return error_result(
                "INVALID_ARGS", f"parse_dates 列不存在：{unknown}", {"available": columns}
            )
        for col in date_columns:
            converted = 0
            for row in rows:
                raw = row.get(col, "")
                if is_missing(raw):
                    continue
                iso = _parse_date(raw)
                if iso is not None and iso != str(raw).strip():
                    row[col] = iso
                    converted += 1
            if converted:
                parsed_dates.append({"column": col, "converted": converted})
        changes["parsed_dates"] = parsed_dates
        operations.append("parse_dates")

    # 输出路径
    if output_path and str(output_path).strip():
        rel_output = str(output_path).strip()
    else:
        rel_output = f"output/clean_{target.stem}.csv"

    out_target, out_size = _write_csv(rel_output, columns, rows)

    journal_record(
        "clean_data",
        outputs=[out_target],
        inputs=[target],
        note=f"rows {rows_in} -> {len(rows)}",
    )

    return {
        "ok": True,
        "data": {
            "input_path": to_workspace_relative(target),
            "output_path": to_workspace_relative(out_target),
            "resolved_from": source,
            "rows_in": rows_in,
            "rows_out": len(rows),
            "rows_removed": rows_in - len(rows),
            "columns": columns,
            "operations": operations,
            "changes": changes,
            "artifact": {
                "name": out_target.name,
                "path": to_workspace_relative(out_target),
                "mime": "text/csv",
                "size": out_size,
            },
        },
    }
