# MiniWorkBuddy 工具契约（阶段 1）

> 角色 B（工具 / 前端 / 交付）维护。本文件是前端、工具注册表、以及 A 的 Agent 内核之间的**唯一命名真源**。
> 任何工具改名必须同步修改：本文件 + `backend/tools/*.py` + A 的 LLM 提示词与 Executor。

版本：v3 · 2026-10-26

---

## 0. 给 A 的关键结论

1. **`compute_stats` 是唯一的统计/摘要工具名**，`summarize_data` 已废弃，不存在并存情况。
   它同时承担两件事：纯数值统计，以及带 `group_by` 的分组聚合摘要。
2. **9 个工具已全部真实实现，注册表中不存在 Mock 回退**。
   你的 `MOCK_TOOLS` 兜底分支现在一条都不会命中（`read_csv` / `clean_data` /
   `compute_stats` / `make_chart` / `render_report` / `write_code_file` / `write_file` 全部命中真实工具）。
3. **我到 GitHub 的出站被网络策略拦死**（`CRYPT_E_NO_REVOCATION_CHECK`），拉不到分支。
   SSE 事件字段已按你发来的 `docs/contract.md` 对齐（`step_start` / `tool_result` /
   `need_confirm` / `replan` / `final` / `error` + `done`，状态用 `error` 而非 `failed`）。

## 0.1 集成时必须保留的两个约定

**① `registry.get_tool(name)` 必须返回 callable，不能返回元数据字典。**
你的 `executor._resolve_tool()` 依次尝试 `get_tool()` → `TOOLS`/`REGISTRY` 字典 →
`getattr(registry, name)`，三条路径都要求拿到 callable。若改成返回 dict，
所有工具会**静默回退到本地 Mock**，联调时显示的"成功"是假的。
需要元数据请用 `get_tool_meta()`。

**② 工具签名必须覆盖 Mock 计划里出现的所有 key。**
你的 `execute_step()` 是 `tool(**safe_args)`，只要 args 里有签名外的 key 就直接
`TypeError`。我在各工具里都加了兼容参数（`input_step` / `deduplicate` /
`metric` / `output` 等），改动签名时请同步保留。

---

## 1. 统一返回结构

所有工具（成功与失败）返回**同构结构**，便于内核直接塞进 SSE 的 `artifact` 字段透传，前端无需分支判断。

```jsonc
// 成功
{ "ok": true, "data": { /* 各工具自定义，见下文 */ } }

// 失败
{
  "ok": false,
  "error": {
    "code": "SANDBOX_VIOLATION",   // 见错误码表
    "message": "路径越界：禁止访问 workspace 之外的文件",
    "detail": { "path": "../etc/passwd", "root": "D:/gh/mini-workbuddy/backend/workspace" }
  }
}
```

### 错误码表

| code | 含义 | 触发场景 |
|---|---|---|
| `INVALID_ARGS` | 参数缺失或类型错误 | 必填参数为空、类型不匹配、枚举值非法、数值越界 |
| `SANDBOX_VIOLATION` | 路径越界 | 含 `..` 逃逸、绝对路径、符号链接指向 workspace 外 |
| `FILE_NOT_FOUND` | 文件不存在 | 目标路径不存在 |
| `NOT_A_DIRECTORY` | 目标不是目录 | 对文件执行 `list_files` |
| `NOT_A_FILE` | 目标不是文件 | 对目录执行 `read_csv` / `read_text` |
| `IS_A_DIRECTORY` | 目标是目录 | 对目录执行 `write_file` |
| `PARSE_ERROR` | 解析失败 | CSV 结构损坏、分隔符错误 |
| `ENCODING_ERROR` | 编码失败 | 指定编码无法解码/编码内容 |
| `IO_ERROR` | 读写失败 | 权限不足、磁盘满、文件被占用 |
| `FILE_TOO_LARGE` | 文件过大 | 超过工具设定的字节上限 |

### 工具元数据结构

注册表里每个工具按下述结构注册，`parameters` 用 JSON Schema 的子集，供内核生成函数调用描述。

```python
{
    "name": "read_csv",
    "description": "读取 CSV 文件，返回列名、行数与前若干行摘要。",
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "CSV 路径，相对 workspace 根目录"},
            "preview_rows": {"type": "integer", "default": 5, "minimum": 1, "maximum": 50}
        },
        "required": ["path"]
    },
    "dangerous": False,
    "fn": <callable>
}
```

---

## 2. 工具清单（9 个）

| # | 工具名 | 用途 | dangerous | 输出 | 状态 |
|---|---|---|---|---|---|
| 1 | `list_files` | 列出目录内容 | 否 | — | ✅ 已实现 |
| 2 | `read_csv` | 读取 CSV 结构摘要 | 否 | — | ✅ 已实现 |
| 3 | `read_text` | 读取纯文本 | 否 | — | ✅ 已实现 |
| 4 | `clean_data` | 数据清洗 | 否 | CSV | ✅ 已实现 |
| 5 | **`compute_stats`** | **数值统计 + 分组聚合摘要** | 否 | CSV | ✅ 已实现 |
| 6 | `make_chart` | 生成图表 | 否 | **SVG** | ✅ 已实现 |
| 7 | `render_report` | 渲染报告 | 否 | HTML / Markdown | ✅ 已实现 |
| 8 | `export_zip` | 打包产物 | 否 | ZIP | ✅ 已实现 |
| 9 | `write_code_file` | 保存代码文件 | **🔴 是** | HTML/CSS/JS/Python 等代码 | ✅ 已实现 |
| 10 | `write_file` | 写入文件 | **🔴 是** | 任意文本 | ✅ 已实现 |

> **图表格式由 PNG 改为 SVG**：本项目依赖清单刻意保持精简（无 matplotlib /
> pandas / Pillow），且当前网络受限无法可靠安装重量级依赖。因此 `make_chart`
> 用纯标准库手写 SVG 渲染器实现 —— 零新增依赖，中文由浏览器渲染，
> 不存在 matplotlib 的字体缺失方块问题。返回 `mime` 为 `image/svg+xml`。

**命名变更记录**

| 版本 | 变更 |
|---|---|
| v1 | 曾计划引入 `summarize_data` 作为业务摘要工具，与 `compute_stats` 并存 |
| v2 | **废弃 `summarize_data`**。其分组聚合能力并入 `compute_stats` 的 `group_by` / `agg` / `top_n` 参数。全仓库代码中不得出现 `summarize_data` |
| v3 | 补齐 `clean_data` / `make_chart` / `render_report` / `export_zip` / `read_text` 的真实实现；图表输出改 SVG |

> 提示：A 之前提过 Mock 计划里写死了 `summarize_data`。请确认提示词、Executor、
> 以及任何测试 fixture 里没有残留引用，否则联调会拿到「未注册的工具」。

---

## 3. 工具详细定义

### 3.1 `list_files`

列出指定目录下的文件与子目录。

**参数**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `path` | string | 否 | `"."` | 目录路径，相对 `workspace/` 根目录 |
| `recursive` | boolean | 否 | `false` | 是否递归遍历子目录 |
| `pattern` | string | 否 | `"*"` | glob 过滤，如 `"*.csv"` |
| `include_dirs` | boolean | 否 | `false` | 结果是否包含目录条目 |
| `limit` | integer | 否 | `500` | 最大请求条目数，1–5000；模型上下文中最多返回 10 个 |

**返回 `data`**

```jsonc
{
  "path": "data",
  "entries": [
    { "name": "sales.csv", "path": "data/sales.csv", "type": "file", "size": 1024, "mtime": "2026-10-26T10:00:00" }
  ],
  "count": 1,
  "total_count": 12,
  "omitted_count": 11,
  "truncated": true,
  "message": "共发现 12 个匹配条目，仅返回最新的 1 个，其余 11 个已省略。"
}
```

---

### 3.2 `read_csv`

读取 CSV，返回所有列名、总行数、最多 5 行样本和本地路径。**不返回全量数据**；大模型后续需要细节时按路径重新调用 `read_csv`。

**参数**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `path` | string | 是 | — | CSV 路径，相对 `workspace/` |
| `preview_rows` | integer | 否 | `5` | 期望预览行数，1–50；Prompt 中最多保留 5 行 |
| `encoding` | string | 否 | `"utf-8"` | 文件编码 |
| `delimiter` | string | 否 | `","` | 分隔符 |

**返回 `data`**

```jsonc
{
  "path": "data/sales.csv",
  "encoding": "utf-8",
  "delimiter": ",",
  "columns": ["date", "product", "quantity", "unit_price"],
  "row_count": 35,
  "sample_rows": 2,
  "preview": [
    ["2026-10-20", "产品A", 12, 99.5],
    ["2026-10-20", "产品B", 8, 149.0]
  ],
  "file_size": 1024,
  "ragged_rows": false,
  "message": "数据已存入本地，路径为 data/sales.csv，共 35 行；为控制上下文只返回前 2 行样本。",
  "reload_hint": "如需详细数据，请调用 read_csv(path=\"data/sales.csv\")。"
}
```

---

### 3.3 `read_text`

读取纯文本文件内容，支持偏移与截断。

**参数**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `path` | string | 是 | — | 文件路径，相对 `workspace/` |
| `encoding` | string | 否 | `"utf-8"` | 文件编码 |
| `offset` | integer | 否 | `0` | 起始字符偏移，≥0 |
| `max_chars` | integer | 否 | `20000` | 最大返回字符数，1–200000 |

**返回 `data`**

```jsonc
{
  "path": "notes.txt",
  "content": "......",
  "total_chars": 8123,
  "returned_chars": 8123,
  "truncated": false
}
```

---

### 3.4 `clean_data`

对 CSV 执行常规清洗，输出新 CSV。

**参数**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `input_path` | string | 否 | 自动解析 | 输入 CSV，相对 `workspace/` |
| `input_step` | string | 否 | — | **上游步骤 id**（A 的 Mock 计划使用），未给 `input_path` 时据此解析 |
| `output_path` | string | 否 | `output/clean_<原名>.csv` | 输出 CSV（自动收敛到 `output/` 下） |
| `drop_duplicates` | boolean | 否 | `true` | 删除完全重复行 |
| `deduplicate` | boolean | 否 | — | `drop_duplicates` 的**别名**，二者任一为 true 即去重 |
| `dropna` | boolean | 否 | `false` | 删除含空值的行 |
| `fillna` | string\|number\|null | 否 | `null` | 空值填充值，`null` 表示不填充 |
| `normalize_columns` | boolean | 否 | `true` | 列名转小写、空格转下划线 |
| `strip_whitespace` | boolean | 否 | `true` | 去除单元格首尾空白 |
| `parse_dates` | array[string] | 否 | `[]` | 需要解析为 `YYYY-MM-DD` 的列名 |

**执行顺序**：`normalize_columns` → `strip_whitespace` → `drop_duplicates`
→ `dropna` → `fillna` → `parse_dates`（记录在返回的 `operations` 里）

**返回 `data`**

```jsonc
{
  "input_path": "data/sales.csv",
  "output_path": "output/clean_sales.csv",
  "resolved_from": "journal",
  "rows_in": 35,
  "rows_out": 33,
  "rows_removed": 2,
  "columns": ["date", "product", "quantity", "unit_price"],
  "operations": ["normalize_columns", "strip_whitespace", "drop_duplicates", "dropna"],
  "changes": { "dropped_duplicates": 1, "dropped_na": 1, "filled_values": 0, "parsed_dates": [] },
  "artifact": { "name": "clean_sales.csv", "path": "output/clean_sales.csv", "mime": "text/csv", "size": 2945 }
}
```

---

### 3.5 `compute_stats` ⭐ canonical

> **唯一的统计 / 摘要工具。原计划的 `summarize_data` 已废弃，其分组聚合能力并入本工具。**
> 不传 `group_by` 时做整体统计；传了就按维度分组聚合，并给出 TOP N 与 highlights。

**参数**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `input_path` | string | 是 | — | 输入 CSV，相对 `workspace/` |
| `columns` | array[string] | 否 | `[]`（全部数值列） | 统计目标列 |
| `metrics` | array[enum] | 否 | 全部 | `count` `sum` `mean` `median` `std` `min` `max` `p25` `p75` |
| `group_by` | array[string] | 否 | `[]`（不分组） | 分组维度，如 `["product"]` |
| `agg` | enum | 否 | `"sum"` | 分组聚合方式：`sum` `mean` `count` `max` `min` |
| `top_n` | integer | 否 | `5` | 返回前 N 个分组，1–50 |
| `sort_by` | string | 否 | 第一个 metric | 排序列 |
| `descending` | boolean | 否 | `true` | 是否降序 |

> ⚠️ 使用提醒：`agg=sum` 对「单价」这类列求和是无意义的（会得到把所有商品单价加总的数字）。
> 调用方应通过 `columns` 显式指定要聚合的数值列，例如 `columns=["quantity","revenue"]`。

**返回 `data`**

不分组时：

```jsonc
{
  "input_path": "data/sales.csv",
  "row_count": 35,
  "group_by": [],
  "agg": null,
  "overall": {
    "quantity": { "count": 35, "sum": 420, "mean": 12.0, "median": 11, "std": 4.2, "min": 5, "max": 22, "p25": 8, "p75": 15 }
  },
  "groups": [],
  "highlights": []
}
```

分组时（`group_by=["product"]`）：

```jsonc
{
  "input_path": "data/sales.csv",
  "row_count": 35,
  "group_by": ["product"],
  "agg": "sum",
  "overall": { "quantity": { "count": 35, "sum": 420, "mean": 12.0 } },
  "groups": [
    { "key": { "product": "智能台灯 Pro" }, "count": 7, "metrics": { "quantity": 96, "revenue": 19104.0 } }
  ],
  "highlights": [
    "智能台灯 Pro 的 quantity 最高：96",
    "总计 5 个分组，覆盖 35 行"
  ]
}
```

---

### 3.6 `make_chart`

按 CSV 数据生成图表，输出 **SVG** 矢量图产物（纯标准库渲染，无外部依赖）。

**参数**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `input_path` | string | 否 | 自动解析 | 输入 CSV，相对 `workspace/` |
| `input_step` | string | 否 | — | **上游步骤 id**（A 的 Mock 计划使用） |
| `chart_type` | enum | 否 | `"bar"` | `bar` `line` `pie` `scatter` `hist` |
| `x` | string | 否 | 自动挑选分类列 | X 轴列名（`hist` 时为被分箱的数值列） |
| `y` | string\|array[string] | 否 | 全部数值列 | Y 轴列名 |
| `title` | string | 否 | `""` | 图表标题 |
| `output_path` | string | 否 | `output/chart_<时间戳>.svg` | 输出 SVG 路径 |
| `agg` | enum | 否 | `"none"` | `none` `sum` `mean` `count` `max` `min`；`none` 时若 X 有重复值会自动改用 `sum` |
| `width` | integer | 否 | `880` | 画布宽度，320–2400 |
| `height` | integer | 否 | `480` | 画布高度，240–1600 |
| `top_n` | integer | 否 | 全部 | 仅取前 N 个分组，1–50 |
| `descending` | boolean | 否 | `true` | 排序方向 |

**返回 `data`**

```jsonc
{
  "input_path": "output/stats_20261026_204151.csv",
  "output_path": "output/chart_20261026_204151.svg",
  "resolved_from": "journal",
  "chart_type": "bar",
  "mime": "image/svg+xml",
  "size": 2273,
  "x": "region",
  "y": ["revenue_sum"],
  "agg_applied": "sum",
  "points": 4,
  "spec": { "x": "region", "y": ["revenue_sum"], "agg": "sum" },
  "artifact": { "name": "chart_20261026_204151.svg", "path": "output/chart_20261026_204151.svg", "mime": "image/svg+xml", "size": 2273 }
}
```

> `y` 传 `sales` 也能命中 `revenue` 或 `revenue_sum`：列名解析内置别名表
> （`sales`/`amount`/`gmv`/`销售额` → `revenue`）与前后缀模糊匹配。

---

### 3.7 `render_report`

把若干段落与图表渲染成一份 HTML（或 Markdown）报告。HTML 报告中的动态图表使用 Apache ECharts 渲染，支持柱状图和折线图动画；`format=markdown` 不渲染 ECharts。

**参数**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `title` | string | 否 | `"执行报告"` | 报告标题 |
| `content` | string | 纯文本任务必填 | — | 完整成品正文，使用纯文本或 Markdown；会作为首个章节注入 HTML/Markdown body |
| `sections` | array[object] | 否 | 自动生成 | 见下 |
| `input_steps` | array[string] | 否 | — | **上游步骤 id 列表**（A 的 Mock 计划使用）；未提供 `sections` 时据此从产物生成章节 |
| `output_path` | string | 否 | `output/report_<时间戳>.html` | 输出路径（自动收敛到 `output/` 下） |
| `output` | string | 否 | — | `output_path` 的**别名** |
| `template` | enum | 否 | `"default"` | `default` `minimal` |
| `include_charts` | boolean | 否 | `true` | 是否渲染静态图片和 ECharts 图表 |
| `chart_type` | enum | 否 | `"bar"` | 顶层图表类型：`bar` 柱状图、`line` 折线图 |
| `chart_title` | string | 否 | `""` | 顶层图表标题 |
| `chart_data` | object/array | 否 | — | 模型传入的图表数据 JSON，支持 `categories` + `series`、`rows`、values 数组或完整 ECharts option |
| `format` | enum | 否 | `"html"` | `html` `markdown`；包含 ECharts 时必须为 `html` |

`sections[]` 结构：

```jsonc
{
  "heading": "区域销量",
  "body": "本周各区域销售额对比如下。",
  "chart_type": "bar",
  "chart_title": "区域销售额",
  "chart_data": {
    "categories": ["华东", "华南", "华北"],
    "series": [{ "name": "销售额", "data": [120, 95, 82] }],
    "type": "bar"
  }
}
```

也可以继续传 `chart_path` 引用已有图片。未传 `sections` 且提供了 `input_steps` 时，工具会读取相关统计 CSV，并自动生成 ECharts 图表。

> HTML 模板会从 jsDelivr 加载 ECharts 5.5.1，并在失败时回退到 unpkg。图表启用 1200ms 动画、响应式 resize、tooltip 和 legend，可被前端 iframe 直接预览。

**返回 `data`**

```jsonc
{
  "title": "本周销售报告",
  "output_path": "output/report_20261026_191500.html",
  "format": "html",
  "template": "default",
  "sections_count": 4,
  "charts_count": 1,
  "content_chars": 0,
  "auto_generated": false,
  "size": 18234,
  "mime": "text/html",
  "artifact": { "name": "report_20261026_191500.html", "path": "output/report_20261026_191500.html", "mime": "text/html", "size": 18234 }
}
```

### 章节自动生成

`content` 非空时会作为首个正文章节注入。纯文本生成任务必须直接提供完整 `content`，不得依赖 journal 自动生成。未提供 `content` 和 `sections` 时，按 `input_steps` 从 journal 取最近若干条产物：

| 产物类型 | 渲染方式 |
|---|---|
| `.csv` | 取前 15 行渲染成表格 |
| `.svg` / `.png` | 内联为图片（`include_charts=true` 时转 base64 data URI） |

journal 为空时返回单章节占位说明，**不伪造任何数据**。

---

### 3.8 `export_zip`

把若干产物文件打包成 zip，便于一次性下载。

**参数**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `files` | array[string] | 否 | 自动收集本轮产物 | 待打包文件，相对 `workspace/` |
| `output_path` | string | 否 | `output/bundle_<时间戳>.zip` | 输出 zip 路径 |
| `base_dir` | string | 否 | `""` | 打包后在 zip 内的前缀目录 |

**返回 `data`**

```jsonc
{
  "output_path": "output/bundle_20261026_191500.zip",
  "file_count": 3,
  "size": 51200,
  "mime": "application/zip",
  "entries": ["clean_sales.csv", "chart_x.svg", "report_x.html"],
  "skipped": [],
  "artifact": { "name": "bundle_20261026_191500.zip", "path": "output/bundle_20261026_191500.zip", "mime": "application/zip", "size": 51200 }
}
```

---

## 3.10 产物解析机制（`input_step` → 真实路径）

`AgentLoop` 不解析 `input_step` 引用，原样透传给工具。为解决这个断链，
所有产出文件的工具都会往 `workspace/output/.artifact_journal.jsonl`
追加一条记录：

```jsonc
{
  "id": "a1b2c3d4e5f6",
  "tool": "compute_stats",
  "kind": "compute_stats",
  "outputs": ["output/stats_20261026_204151.csv"],
  "inputs": ["output/clean_sales.csv"],
  "note": "agg=sum, group_by=['region']",
  "timestamp": "2026-10-26T12:41:51.123456+00:00"
}
```

下游工具解析输入的优先级：

1. 显式 `input_path` → `resolved_from: "explicit"`
2. `input_step` 存在 → 取 journal 最近一条匹配记录 → `resolved_from: "journal"`
3. 扫描 workspace（`output/` 下最新的 → `data/sales.csv` → 任意）→ `resolved_from: "auto"`
4. 全部失败 → 返回 `INVALID_ARGS`，**不猜测、不伪造**

`resolved_from` 会写进返回值，便于排查「这一步到底读了哪个文件」。

**已知限制**：多会话并发时共享同一份 journal，理论上可能串台。彻底解法是由 A 在
`execute_step` 里把 `step.id` 注入工具调用。

---

### 3.9 `write_code_file` 🔴 dangerous

用于 HTML、CSS、JavaScript、Python 等代码生成任务。模型必须把完整代码放进 `content` JSON 字符串，不允许把代码直接输出到 JSON 之外。

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `path` | string | 是 | 保存路径，例如 `output/snake.html` |
| `content` | string | 是 | 完整代码内容 |
| `language` | string | 是 | `html`、`css`、`javascript`、`python` 等 |
| `create_dirs` | boolean | 否 | 自动创建父目录，默认 `true` |

执行前必须通过 `need_confirm` / `/api/confirm/...` 获得用户批准。

### 3.10 `write_file` 🔴 dangerous

写入文件。**标记为 dangerous，供后续二次确认机制接入**：内核在调用前必须先向前端发起确认，用户同意后才真正执行。

**参数**

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `path` | string | 是 | — | 目标路径，相对 `workspace/` |
| `content` | string | 是 | — | 文件内容 |
| `mode` | enum | 否 | `"overwrite"` | `overwrite` `append` |
| `encoding` | string | 否 | `"utf-8"` | 写入编码 |
| `create_dirs` | boolean | 否 | `true` | 父目录不存在时自动创建 |

**返回 `data`**

```jsonc
{ "path": "output/result.md", "bytes_written": 2048, "mode": "overwrite", "encoding": "utf-8" }
```

---

## 4. 沙箱约定

所有涉及路径的工具统一走 `backend/tools/sandbox.py`：

1. 根目录 = `backend/workspace/`（运行时 `Path(__file__).resolve()` 上溯得到，不依赖 CWD）
2. 拒绝绝对路径输入（`/etc/passwd`、`C:\...`）与空字符串
3. `Path.resolve()` 解析 `..` 与符号链接后，用 `os.path.commonpath([root, target]) == root` 校验在根内
4. 校验失败统一抛 `SandboxViolation`，由工具捕获后转为 `{"ok": false, "error": {...}}`
5. 写入类工具额外限制：单文件上限 5 MB，禁止覆盖 `sandbox.py` 等源码文件

---

## 5. SSE 事件契约

> 本节内容**以 A 的 `docs/contract.md` 为准**，此处为前端视角的摘录。
> 两者冲突时以 A 的文档为准，改前端。

```
GET /api/stream/{session_id}
Content-Type: text/event-stream
```

传输约定（来自 A 的契约）：

- **不使用 SSE 的 `event:` 字段**，客户端读取 `data:` 中的 JSON，按 JSON 的 `type` 分发
- 每个 `data:` 行是一个完整、单行的 JSON 对象，后跟一个空行
- 连接建立后**先补发本轮已产生的事件**，再推送实时事件
- 复用 `session_id` 开新一轮时，事件列表从新一轮的 `plan` 开始
- `final` / `error` 之后服务端结束响应，**客户端必须主动 `close()`**
- 断线重连后服务端从头重放，前端按 `(session_id, type, step_id, timestamp)` 去重

### 5.1 事件结构（10 个字段始终存在）

```jsonc
{
  "session_id": "3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7",
  "type": "step_start",
  "step_id": "step-1",
  "title": "读取 CSV",
  "tool": "read_csv",
  "args": { "path": "data/sales.csv" },
  "status": "running",
  "message": "正在读取 CSV 文件",
  "artifact": null,
  "timestamp": "2026-10-26T10:30:01.123456+00:00"
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `session_id` | string | 会话 ID，后端生成（UUID v4） |
| `type` | string | 见 5.2 |
| `step_id` | string \| null | 步骤 ID；计划级与任务级事件为 `null` |
| `title` | string \| null | 展示标题 |
| `tool` | string \| null | 工具名 |
| `args` | object \| null | 工具参数；`plan` 事件中承载完整 Plan |
| `status` | string \| null | `pending` `running` `success` `error` `skipped` |
| `message` | string \| null | 面向用户的简短说明 |
| `artifact` | object \| null | JSON 结果；`final` 含 `goal`/`completed_steps`/`artifacts` |
| `timestamp` | string | ISO 8601，UTC |

### 5.2 事件类型

| `type` | 用途 | 前端行为 |
|---|---|---|
| `plan` | 计划已生成，`args` 为完整 Plan | 渲染步骤列表 |
| `step_start` | 某步开始执行 | 蓝色 running 行 |
| `tool_result` | 某步执行完成；成功/失败/跳过都用此事件 | 按 `status` 着色 |
| `need_confirm` | 危险工具等待确认，主循环已挂起 | **弹确认条 + POST 确认接口** |
| `replan` | 工具失败后重规划，`artifact` 含失败 Observation 与次数 | 黄色提示行 |
| `final` | 任务结束，`artifact` 为汇总；拒绝时 `status=skipped` | 绿色 + 关闭连接 |
| `error` | 规划或执行失败 | 红色 + 关闭连接 |
| `done` | 连接结束 | 关闭连接 |

### 5.3 Plan / Step 结构

```jsonc
{
  "goal": "分析销售数据…",
  "steps": [
    {
      "id": "step-1",           // string
      "title": "读取 CSV",
      "tool": "read_csv",
      "args": { "path": "data/sales.csv" },
      "reason": "获取分析所需基础数据"
    }
  ]
}
```

### 5.4 危险操作确认

收到 `need_confirm` 后**必须**调用，否则主循环一直挂起：

```
POST /api/confirm/{session_id}/{step_id}
{"approved": true, "message": "可选说明，≤1000 字符"}
```

- 成功 `200`：`{"session_id","step_id","approved","status":"resolved"}`
- `404`：会话不存在
- `409`：该步骤无待确认操作，或确认已被处理

### 5.5 HTTP API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/tasks` | 创建任务，body `{task, session_id?}`，返回 `202 {session_id, status}` |
| GET | `/api/stream/{session_id}` | SSE 事件流 |
| POST | `/api/confirm/{session_id}/{step_id}` | 危险操作确认 |
| GET | `/api/sessions/{session_id}` | 会话历史（JSONL） |
| GET | `/api/artifacts/{session_id}/{filename}` | 在线预览（`inline`） |
| GET | `/api/download/{session_id}/{filename}` | 下载（`attachment`） |

产物查找顺序：`workspace/sessions/{sid}/` → `workspace/output/{sid}/` → `workspace/output/`

