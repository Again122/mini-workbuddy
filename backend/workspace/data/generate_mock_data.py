"""生成样例销售数据 sales.csv。

可重复执行：固定随机种子，输出 deterministic。

用法：
    python backend/workspace/data/generate_mock_data.py
"""

from __future__ import annotations

import csv
import random
from datetime import date, timedelta
from pathlib import Path

OUTPUT_PATH = Path(__file__).resolve().parent / "sales.csv"

SEED = 20261026

# 产品名称 / 品类 / 单价（元）
PRODUCTS = [
    ("智能台灯 Pro", "家居", 199.0),
    ("无线降噪耳机", "数码", 899.0),
    ("便携榨汁杯", "厨房", 129.0),
    ("人体工学椅", "家居", 1299.0),
    ("机械键盘 87 键", "数码", 459.0),
]

# 渠道 / 地区 / 销售员
CHANNELS = ["线上商城", "线下门店", "直播带货"]
REGIONS = ["华东", "华北", "华南", "西南"]
SALES_REPS = ["张伟", "李娜", "王强", "刘洋"]

# 各渠道销量系数：直播带货波动最大，线下最稳
CHANNEL_FACTOR = {"线上商城": 1.0, "线下门店": 0.8, "直播带货": 1.6}

COLUMNS = [
    "date",
    "product",
    "category",
    "quantity",
    "unit_price",
    "revenue",
    "channel",
    "region",
    "sales_rep",
]


def _week_start(anchor: date) -> date:
    """返回 anchor 所在周的周一。"""
    return anchor - timedelta(days=anchor.weekday())


def _make_rows(week_start: date) -> list[dict]:
    rng = random.Random(SEED)
    rows: list[dict] = []

    for offset in range(7):
        day = week_start + timedelta(days=offset)
        weekday = day.weekday()

        # 周末门店流量高，周中平稳
        day_factor = 1.25 if weekday >= 5 else 1.0

        for product, category, unit_price in PRODUCTS:
            channel = rng.choice(CHANNELS)

            base = rng.randint(6, 18)
            quantity = int(base * CHANNEL_FACTOR[channel] * day_factor)
            quantity = max(1, quantity + rng.randint(-3, 3))

            rows.append(
                {
                    "date": day.isoformat(),
                    "product": product,
                    "category": category,
                    "quantity": quantity,
                    "unit_price": f"{unit_price:.2f}",
                    "revenue": f"{quantity * unit_price:.2f}",
                    "channel": channel,
                    "region": rng.choice(REGIONS),
                    "sales_rep": rng.choice(SALES_REPS),
                }
            )

    rows.sort(key=lambda r: (r["date"], r["product"]))
    return rows


def generate(output_path: Path = OUTPUT_PATH, *, anchor: date | None = None) -> int:
    """生成 sales.csv，返回写入的数据行数（不含表头）。"""
    week_start = _week_start(anchor or date.today())
    rows = _make_rows(week_start)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    return len(rows)


def main() -> None:
    count = generate()
    print(f"已生成 {OUTPUT_PATH}")
    print(f"数据行数：{count}")
    print(f"列：{', '.join(COLUMNS)}")


if __name__ == "__main__":
    main()
