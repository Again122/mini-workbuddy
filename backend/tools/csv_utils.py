"""共享的 CSV 读取逻辑。

被 file_tools.read_csv 与 data_tools.compute_stats 复用，
保证两处对「数值列」的判定口径完全一致。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .errors import ToolInputError
from .sandbox import MAX_READ_BYTES, resolve


__all__ = ["as_list", "is_number", "read_rows", "resolve_column"]


# 列名别名：LLM 常见的中英文叫法 → 本项目样例 CSV 的真实列名
COLUMN_ALIASES: dict[str, str] = {
    "sales": "revenue",
    "sale": "revenue",
    "amount": "revenue",
    "gmv": "revenue",
    "revenue": "revenue",
    "salesamount": "revenue",
    "region": "region",
    "area": "region",
    "product": "product",
    "item": "product",
    "goods": "product",
    "date": "date",
    "day": "date",
    "quantity": "quantity",
    "qty": "quantity",
    "units": "quantity",
    "unitssold": "quantity",
    "price": "unit_price",
    "unitprice": "unit_price",
    "channel": "channel",
    "category": "category",
    "销售额": "revenue",
    "金额": "revenue",
    "收入": "revenue",
    "营业额": "revenue",
    "区域": "region",
    "地区": "region",
    "产品": "product",
    "商品": "product",
    "日期": "date",
    "销量": "quantity",
    "数量": "quantity",
    "单价": "unit_price",
    "价格": "unit_price",
    "渠道": "channel",
    "类别": "category",
    "品类": "category",
}


def _norm(value: Any) -> str:
    """列名归一化：小写 + 非字母数字转下划线 + 折叠重复下划线。"""
    text = "".join(
        ch if ch.isalnum() else "_" for ch in str(value).strip().lower()
    )
    while "__" in text:
        text = text.replace("__", "_")
    return text.strip("_")


def resolve_column(name: Any, columns: list[str]) -> str | None:
    """列名解析：精确匹配 → 忽略大小写 → 归一化 → 别名 → 前后缀模糊匹配。

    最后一步的模糊匹配是必需的：compute_stats 产出的 CSV 列名为
    `revenue_sum`，而 LLM 很可能仍然传 `sales` 或 `revenue`。
    """
    if not name:
        return None

    text = str(name).strip()
    if text in columns:
        return text

    lowered = {str(col).strip().lower(): col for col in columns}
    if text.lower() in lowered:
        return lowered[text.lower()]

    key = _norm(text)
    normalized = {_norm(col): col for col in columns}
    if key in normalized:
        return normalized[key]

    alias = COLUMN_ALIASES.get(key)
    if alias:
        alias_key = _norm(alias)
        if alias_key in normalized:
            return normalized[alias_key]

    # 前/后缀模糊匹配：revenue_sum / sum_revenue 都能匹配 revenue / sales
    for candidate in (key, alias or ""):
        candidate_key = _norm(candidate)
        if not candidate_key:
            continue
        for norm_col, original in normalized.items():
            if norm_col.startswith(candidate_key + "_") or norm_col.endswith("_" + candidate_key):
                return original

    return None


def as_list(value: Any) -> list[str]:
    """把 str / list / tuple / None 统一成字符串列表。

    LLM 与 Mock 计划经常把数组参数写成单个字符串（如 group_by="region"），
    直接迭代会把字符串拆成字符序列。这里统一归一化。
    """
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()]


def is_number(value: str) -> bool:
    """空字符串不算数值，避免空值污染统计口径。"""
    if value is None:
        return False
    text = value.strip()
    if not text:
        return False
    try:
        float(text)
    except ValueError:
        return False
    return True


def read_rows(raw_path: str, encoding: str = "utf-8", delimiter: str = ","):
    """读取 CSV，返回 (target_path, columns, rows)。

    rows 为 dict 列表；列数不足的行用空串补齐。
    """
    if not isinstance(delimiter, str) or len(delimiter) != 1:
        raise ToolInputError("INVALID_ARGS", "delimiter 必须是单个字符", {"delimiter": delimiter})

    target = resolve(raw_path)

    if target.is_dir():
        raise ToolInputError("NOT_A_FILE", f"目标是目录，不是 CSV 文件：{raw_path}", {"path": raw_path})

    size = target.stat().st_size
    if size > MAX_READ_BYTES:
        raise ToolInputError(
            "FILE_TOO_LARGE", f"文件超过 {MAX_READ_BYTES} 字节上限", {"path": raw_path, "size": size}
        )

    import csv

    with target.open("r", encoding=encoding, newline="") as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        try:
            header = next(reader)
        except StopIteration:
            raise ToolInputError("PARSE_ERROR", f"CSV 为空，没有表头：{raw_path}", {"path": raw_path})

        columns = [h.strip() for h in header]
        width = len(columns)

        rows: list[dict] = []
        ragged = False
        for row in reader:
            if not row:
                continue
            if len(row) != width:
                ragged = True
            if len(row) < width:
                row = row + [""] * (width - len(row))
            rows.append(dict(zip(columns, row[:width])))

    return target, columns, rows, ragged
