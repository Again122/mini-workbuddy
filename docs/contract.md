# MiniWorkBuddy 前后端接口契约（最终版 / 阶段 5）

本文档定义前端与后端之间稳定的传输格式。除明确说明外，请求和响应均使用 UTF-8 编码的 JSON。

## 1. 通用约定

- 会话 ID（`session_id`）由后端在创建任务时生成，当前实现使用 UUID v4 字符串。
- 所有时间戳均为 ISO 8601 字符串；后端生成的时间使用 UTC，例如 `2026-10-26T10:30:00.123456+00:00`。
- SSE 事件对象中的 10 个字段始终存在。没有值的字段必须显式返回 `null`，前端不应依赖字段缺省。
- 设置 `LLM_MOCK=1` 时使用确定性 Mock 计划；否则使用 `.env` 中配置的 OpenAI 兼容模型。
- A 的 FastAPI 应用在 `/` 同源托管 `frontend/`；前端默认使用 `location.origin` 连接 API。

## 2. 创建任务

### `POST /api/tasks`

创建一次 Agent 任务并立即返回会话 ID。任务在后台开始执行，前端随后连接 SSE 接口接收事件。

请求头：

```http
Content-Type: application/json
```

请求体：

```json
{
  "task": "分析销售数据，统计各区域销售额并生成图表和报告",
  "session_id": null,
  "provider": "deepseek",
  "api_key": "sk-...",
  "base_url": null,
  "model_name": null
}
```

字段说明：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `task` | string | 是 | 用户原始任务，不能是空字符串 |
| `session_id` | string \| null | 否 | 已有会话 ID；传入后作为多轮任务继续执行 |
| `provider` | string \| null | 否 | BYOK 提供商 ID，默认使用服务端环境配置 |
| `api_key` | string \| null | 否 | 本次任务使用的 API Key；不会写入 Trace |
| `base_url` | string \| null | 否 | 自定义 Base URL；为空时使用提供商默认值 |
| `model_name` | string \| null | 否 | 自定义模型名，优先级高于提供商默认模型 |

成功响应：`202 Accepted`

```json
{
  "session_id": "3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7",
  "status": "accepted"
}
```

错误响应：

- `404 Not Found`：传入的 `session_id` 不存在。
- `409 Conflict`：该会话上一轮任务仍在执行。
- `422 Unprocessable Entity`：请求体校验失败，使用 FastAPI 标准校验错误结构。
- `500 Internal Server Error`：服务内部错误。

### BYOK 模型提供商

| provider | 默认 base_url | 默认 model_name |
| --- | --- | --- |
| `deepseek` | `https://api.deepseek.com/v1` | `deepseek-chat` |
| `moonshot` | `https://api.moonshot.cn/v1` | `moonshot-v1-8k` |
| `zhipu` | `https://open.bigmodel.cn/api/paas/v4/` | `glm-4` |
| `aliyun` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-max` |
| `baichuan` | `https://api.baichuan-ai.com/v1` | `Baichuan4` |
| `siliconflow` | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-7B-Instruct` |
| `ollama` | `http://localhost:11434/v1` | `qwen2.5` |
| `openai` | `https://api.openai.com/v1` | `gpt-4o-mini` |

客户端传入的 `base_url` 和 `model_name` 会覆盖提供商默认值。Ollama 通常不需要 API Key；其他提供商缺少 Key 时返回结构化错误。

## 3. 订阅任务事件

### `GET /api/stream/{session_id}`

响应类型为 `text/event-stream`。服务端以 SSE 的 `data:` 行发送 JSON，每个事件后跟一个空行：

```text
data: {"session_id":"...","type":"plan",...}

data: {"session_id":"...","type":"step_start",...}

```

传输约定：

- 不使用 SSE 的 `event:` 字段；客户端读取 `data:` 中的 JSON，并按 JSON 的 `type` 字段分发。
- 每一行 `data:` 中是一个完整、单行的 JSON 对象。
- 连接建立后，服务端先补发当前轮已经产生的事件，再推送后续实时事件。
- 复用已有 `session_id` 开始新一轮时，SSE 事件列表从新一轮的 `plan` 开始；完整跨轮历史通过 `GET /api/sessions/{session_id}` 查询。
- 在 `final` 或 `error` 事件之后，服务端结束本次 HTTP 响应。客户端收到终态事件后应主动关闭 `EventSource`，避免自动重连。
- 会话不存在时返回 `404 Not Found`。
- 网络中断后允许重新连接；服务端会从已保存事件的开头重放。前端应按 `(session_id, type, step_id, timestamp)` 自行去重。

### 3.1 SSE 事件结构

每个事件对象的格式固定为：

```json
{
  "session_id": "3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7",
  "type": "step_start",
  "step_id": "step-1",
  "title": "读取 CSV",
  "tool": "read_csv",
  "args": {
    "path": "data/sales.csv"
  },
  "status": "running",
  "message": "正在读取 CSV 文件",
  "artifact": null,
  "timestamp": "2026-10-26T10:30:01.123456+00:00"
}
```

字段说明：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `session_id` | string | 当前任务会话 ID |
| `type` | string | 事件类型，见下表 |
| `step_id` | string \| null | 当前步骤 ID；计划级和任务级事件为 `null` |
| `title` | string \| null | 展示标题 |
| `tool` | string \| null | 当前调用或计划调用的工具名 |
| `args` | object \| null | 工具参数；`plan` 事件中承载完整 `Plan` 对象 |
| `status` | string \| null | `pending`、`running`、`success`、`error`、`skipped` 之一 |
| `message` | string \| null | 面向用户的简短状态说明 |
| `artifact` | object \| null | 工具或任务的 JSON 结果，不直接返回二进制内容；`final` 事件包含 `goal`、`completed_steps`（步骤 ID 数组）和 `artifacts` |
| `timestamp` | string | 事件生成时间，ISO 8601 |

当前事件类型：

| `type` | 用途 |
| --- | --- |
| `plan` | 计划已生成；`args` 为完整计划 JSON |
| `step_start` | 某个步骤开始执行；`args` 为该步骤参数 |
| `tool_result` | 某个步骤执行完成；失败、跳过和执行成功都使用此事件 |
| `need_confirm` | 危险工具等待用户确认；前端必须调用确认接口，流会保持打开 |
| `replan` | 工具执行失败后启动自我修复；`artifact` 包含失败步骤、结构化 Observation、Traceback 文本和重规划次数 |
| `final` | 整个任务结束；`artifact` 为任务汇总结果；用户拒绝危险操作时 `status` 为 `skipped` |
| `error` | 规划或执行失败；`message` 为错误说明 |

### 3.2 计划 JSON

`plan` 事件的 `args` 使用以下结构：

```json
{
  "is_chat": false,
  "reply_content": null,
  "goal": "分析销售数据，统计各区域销售额并生成图表和报告",
  "steps": [
    {
      "id": "step-1",
      "title": "读取 CSV",
      "tool": "read_csv",
      "args": {
        "path": "data/sales.csv"
      },
      "reason": "获取后续分析和图表所需的基础数据"
    }
  ]
}
```

字段说明：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `is_chat` | boolean | `true` 表示闲聊回复；`false` 表示需要执行任务 |
| `reply_content` | string \| null | 闲聊回复文本；任务模式为 `null` |
| `goal` | string | 本次任务目标；闲聊模式为空字符串 |
| `steps` | array | 有序执行步骤；闲聊模式为空数组 |
| `steps[].id` | string | 会话内唯一的步骤 ID |
| `steps[].title` | string | 步骤展示名称 |
| `steps[].tool` | string | 要执行的工具名 |
| `steps[].args` | object | 传给工具的参数 |
| `steps[].reason` | string | 选择该步骤的原因 |

真实工具注册表共提供 9 个工具：

1. `list_files`
2. `read_csv`
3. `read_text`
4. `clean_data`
5. `compute_stats`
6. `make_chart`
7. `render_report`
8. `export_zip`
9. `write_code_file`
10. `write_file`

Mock 模式的固定计划只使用其中 4 个：

1. `read_csv`
2. `clean_data`
3. `compute_stats`
4. `render_report`（读取统计 CSV 并生成 ECharts HTML 报告）

工具执行采用真实注册表优先策略：`backend/tools/registry.py` 中存在同名真实工具时优先调用；某个工具尚未交付时，仅该工具回退到本地 Mock。

此外，`write_file` 和 `write_code_file` 是危险工具，执行前必须发送 `need_confirm` 并等待用户确认。代码生成任务固定使用 `write_code_file`，参数为 `path`、`content`、`language`。

所有文件路径参数均以 `backend/workspace/` 为根目录，禁止绝对路径和包含 `..` 的路径穿越。

### 3.3 闲聊与任务分流

LLM 返回的 Plan 必须包含 `is_chat` 字段：

- `is_chat: true`：输入为闲聊、问候、身份询问等，不生成步骤。主循环直接发送一个 `final` 事件，不经过 Executor。
- `is_chat: false`：输入为执行任务，按原有 `plan → step_start → tool_result → final` 流程执行。

闲聊 final 示例：

```json
{
  "session_id": "3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7",
  "type": "final",
  "step_id": null,
  "title": "MiniWorkBuddy",
  "tool": null,
  "args": null,
  "status": "success",
  "message": "你好！我是 MiniWorkBuddy。",
  "artifact": {
    "is_chat": true,
    "reply_content": "你好！我是 MiniWorkBuddy。"
  },
  "timestamp": "2026-10-27T10:30:00+00:00"
}
```

### 3.4 完整事件序列

Mock 模式一次成功任务至少产生以下事件：

1. 一个 `plan` 事件；
2. 每个计划步骤各一个 `step_start` 和一个 `tool_result`；
3. 一个 `final` 事件。

如果工具失败，会先产生 `replan` 事件，再执行重新规划后的步骤；最多重新规划 2 次。如果危险操作被拒绝，会产生 `tool_result(skipped)` 和 `final(skipped)`。

示例：

```text
data: {"session_id":"s-1","type":"plan","step_id":null,"title":"执行计划已生成","tool":null,"args":{"goal":"分析销售数据","steps":[{"id":"step-1","title":"读取 CSV","tool":"read_csv","args":{"path":"data/sales.csv"},"reason":"读取原始数据"}]},"status":"success","message":"共 1 个步骤","artifact":null,"timestamp":"2026-10-26T10:30:00+00:00"}

data: {"session_id":"s-1","type":"step_start","step_id":"step-1","title":"读取 CSV","tool":"read_csv","args":{"path":"data/sales.csv"},"status":"running","message":"正在执行：读取 CSV","artifact":null,"timestamp":"2026-10-26T10:30:01+00:00"}

data: {"session_id":"s-1","type":"tool_result","step_id":"step-1","title":"读取 CSV","tool":"read_csv","args":null,"status":"success","message":"读取 CSV 完成","artifact":{"path":"data/sales.csv","rows":120,"columns":["date","region","sales"]},"timestamp":"2026-10-26T10:30:02+00:00"}

data: {"session_id":"s-1","type":"final","step_id":null,"title":"任务完成","tool":null,"args":null,"status":"success","message":"任务已完成，共执行 1 个步骤","artifact":{"goal":"分析销售数据","completed_steps":["step-1"],"artifacts":[{"path":"data/sales.csv","rows":120}]},"timestamp":"2026-10-26T10:30:03+00:00"}

```

### 3.5 确认危险操作

当 SSE 中出现 `need_confirm` 事件时，Agent 主循环已经挂起，不会执行该工具。前端应调用：

#### `POST /api/confirm/{session_id}/{step_id}`

请求体：

```json
{
  "approved": true,
  "message": "允许写入报告文件"
}
```

字段说明：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `approved` | boolean | 是 | `true` 表示允许执行，`false` 表示拒绝 |
| `message` | string \| null | 否 | 可选的确认说明，最多 1000 字符 |

成功响应：`200 OK`

```json
{
  "session_id": "3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7",
  "step_id": "step-3",
  "approved": true,
  "status": "resolved"
}
```

错误响应：

- `404 Not Found`：会话不存在。
- `409 Conflict`：该步骤当前没有待确认操作，或确认已经被处理。

确认为 `true` 后，主循环继续执行并发送对应的 `tool_result`。确认为 `false` 后，主循环发送 `tool_result(skipped)` 和 `final(skipped)` 并结束会话。


### 3.6 Trace 持久化与会话查询

每个会话的执行记录以 JSONL 保存到：

```text
backend/workspace/sessions/{session_id}/trace.jsonl
```

文件会在首次写入时自动创建。每行是一个独立 JSON 对象，记录类型包括：

- `record_type: "state"`：`turn_started`、`confirmation_resolved`、`turn_finished` 等状态更新。
- SSE 事件：`plan`、`step_start`、`tool_result`、`need_confirm`、`replan`、`final`、`error`。

多轮任务会先读取旧 trace，并按轮次压缩为“历史任务目标 + 历史执行轨迹 + 最终结论 + 可复用文件”。Goal 与最终结论始终保留；中间 `step_start` / `tool_result` 会被合并为简短轨迹。模型需要旧文件细节时，应通过 `read_csv` 或 `read_text` 按路径重新加载。历史上下文仍受 `LLM_MAX_CONTEXT_CHARS`（默认 12000 字符）保护。

### `GET /api/sessions/{session_id}`

返回该会话完整的 JSONL 执行记录。

成功响应：`200 OK`

```json
{
  "session_id": "3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7",
  "records": [
    {
      "record_type": "state",
      "session_id": "3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7",
      "state": "turn_started",
      "task": "分析销售数据",
      "timestamp": "2026-10-26T10:30:00+00:00"
    },
    {
      "session_id": "3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7",
      "type": "final",
      "step_id": null,
      "title": "任务完成",
      "tool": null,
      "args": null,
      "status": "success",
      "message": "任务已完成",
      "artifact": {},
      "timestamp": "2026-10-26T10:30:03+00:00"
    }
  ]
}
```

错误响应：

- `404 Not Found`：会话不存在或 trace 文件不存在。
- `500 Internal Server Error`：trace 读取失败。


### 3.7 鲁棒性与超时

- Agent 主循环中的未预期异常会转换为 SSE `error` 事件，不会使 uvicorn 进程退出。
- FastAPI 未捕获异常统一返回结构化 500：

```json
{
  "error": {
    "type": "internal_error",
    "message": "Internal server error",
    "path": "/api/tasks"
  }
}
```

- 真实 LLM 单次 HTTP 请求默认超时为 60 秒，可通过 `OPENAI_TIMEOUT_SECONDS` 调整。
- 一次完整规划流程默认总超时为 120 秒，可通过 `LLM_TOTAL_TIMEOUT_SECONDS` 调整。
- 模型提供方返回 `429` 或 `5xx` 时，客户端默认最多尝试 5 次，并使用指数退避与随机抖动；可通过 `LLM_MAX_ATTEMPTS` 调整尝试次数。
- Plan 响应先使用严格 JSON 解析，失败后使用 `json-repair` 自动修复；格式重试最多 2 次。
- 两次仍无法生成合法 Plan 时，SSE 返回 `error`，message 为：`AI 返回格式异常，请换个说法重试，或检查模型是否支持 JSON 模式。`
- 每次真实 LLM 请求都会记录并打印 `prompt_tokens`、`completion_tokens` 和 `total_tokens`；桌面版同时写入 `desktop.log`。
- 超时会被转换成 `error` 事件推送给前端，不会无限等待。


## 4. 成品预览与下载

成品接口只允许访问普通文件，不提供目录列表。`filename` 是相对路径，可包含子目录，但必须位于以下目录之一：

1. `backend/workspace/sessions/{session_id}/`
2. `backend/workspace/output/{session_id}/`
3. `backend/workspace/output/`

查找时按上述顺序命中第一个存在且合法的文件。调用方必须使用已经存在的 `session_id`。

路径安全规则：

- 禁止绝对路径、Windows 盘符和其他含 `:` 的路径。
- 禁止任何包含 `..` 的路径段。
- 禁止空字符 `\x00`。
- 使用 `Path.resolve()` 解析后，最终路径必须仍位于允许的根目录内，防止 symlink 越界。
- 目标必须是普通文件，目录、socket、设备文件等一律拒绝。

### `GET /api/artifacts/{session_id}/{filename:path}`

用于 iframe 或浏览器内联预览 HTML、图片、CSV、Markdown 等成品。

成功响应：`200 OK`

- `Content-Type`：按文件扩展名推断，例如 HTML 为 `text/html`、CSV 为 `text/csv`、ZIP 为 `application/zip`。
- `Content-Disposition`：`inline`。
- `X-Content-Type-Options: nosniff`。
- `Cache-Control: no-store`。

示例：

```http
GET /api/artifacts/3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7/reports/report.html
```

### `GET /api/download/{session_id}/{filename:path}`

用于下载报告、CSV、ZIP 等成品。

成功响应：`200 OK`

- `Content-Type`：按文件扩展名推断。
- `Content-Disposition: attachment; filename=...`，浏览器应触发下载。
- `X-Content-Type-Options: nosniff`。
- `Cache-Control: no-store`。

示例：

```http
GET /api/download/3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7/shared/report.zip
```

错误响应：

- `400 Bad Request`：路径包含绝对路径、盘符、`..`、空字符或解析后越界。
- `404 Not Found`：会话不存在、文件不存在，或目标不是普通文件。


## 5. 数据模型对应关系

- `TaskRequest`：`POST /api/tasks` 请求体。
- `TaskAccepted`：`POST /api/tasks` 成功响应体。
- `SessionHistoryResponse`：会话完整 trace 查询响应体。
- `ConfirmRequest`：危险操作确认请求体。
- `ConfirmResponse`：危险操作确认响应体。
- `Step`：计划中的单一步骤。
- `Plan`：计划级 JSON。
- `AgentEvent`：所有 SSE `data:` JSON 对象。
- `EventType` / `EventStatus`：事件类型和状态枚举。

实现位于 `backend/agent/schemas.py`，前端类型应与本契约保持一致。
