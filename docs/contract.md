# MiniWorkBuddy 前后端接口契约（阶段 1）

本文档定义前端与后端之间稳定的传输格式。除明确说明外，请求和响应均使用 UTF-8 编码的 JSON。

## 1. 通用约定

- 会话 ID（`session_id`）由后端在创建任务时生成，当前实现使用 UUID v4 字符串。
- 所有时间戳均为 ISO 8601 字符串；后端生成的时间使用 UTC，例如 `2026-10-26T10:30:00.123456+00:00`。
- SSE 事件对象中的 10 个字段始终存在。没有值的字段必须显式返回 `null`，前端不应依赖字段缺省。
- 当前阶段只支持 Mock 执行。启动后端时必须设置环境变量 `LLM_MOCK=1`。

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
  "task": "分析销售数据，统计各区域销售额并生成图表和报告"
}
```

字段说明：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `task` | string | 是 | 用户原始任务，不能是空字符串 |

成功响应：`202 Accepted`

```json
{
  "session_id": "3c0f2f94-0e3b-4ef5-8ed7-31cc0ad779a7",
  "status": "accepted"
}
```

错误响应：

- `422 Unprocessable Entity`：请求体校验失败，使用 FastAPI 标准校验错误结构。
- `500 Internal Server Error`：服务内部错误。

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
- 连接建立后，服务端先补发该会话已经产生的事件，再推送后续实时事件。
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
| `tool_result` | 某个步骤执行完成；`artifact` 为工具结果 |
| `final` | 整个任务完成；`artifact` 为任务汇总结果 |
| `error` | 规划或执行失败；`message` 为错误说明 |

### 3.2 计划 JSON

`plan` 事件的 `args` 使用以下结构：

```json
{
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
| `goal` | string | 本次任务目标 |
| `steps` | array | 有序执行步骤 |
| `steps[].id` | string | 会话内唯一的步骤 ID |
| `steps[].title` | string | 步骤展示名称 |
| `steps[].tool` | string | 要执行的工具名 |
| `steps[].args` | object | 传给工具的参数 |
| `steps[].reason` | string | 选择该步骤的原因 |

Mock 模式的固定工具顺序为：

1. `read_csv`
2. `clean_data`
3. `summarize_data`
4. `make_chart`
5. `render_report`

### 3.3 完整事件序列

Mock 模式一次成功任务至少产生以下事件：

1. 一个 `plan` 事件；
2. 每个计划步骤各一个 `step_start` 和一个 `tool_result`；
3. 一个 `final` 事件。

示例：

```text
data: {"session_id":"s-1","type":"plan","step_id":null,"title":"执行计划已生成","tool":null,"args":{"goal":"分析销售数据","steps":[{"id":"step-1","title":"读取 CSV","tool":"read_csv","args":{"path":"data/sales.csv"},"reason":"读取原始数据"}]},"status":"success","message":"共 1 个步骤","artifact":null,"timestamp":"2026-10-26T10:30:00+00:00"}

data: {"session_id":"s-1","type":"step_start","step_id":"step-1","title":"读取 CSV","tool":"read_csv","args":{"path":"data/sales.csv"},"status":"running","message":"正在执行：读取 CSV","artifact":null,"timestamp":"2026-10-26T10:30:01+00:00"}

data: {"session_id":"s-1","type":"tool_result","step_id":"step-1","title":"读取 CSV","tool":"read_csv","args":null,"status":"success","message":"读取 CSV 完成","artifact":{"path":"data/sales.csv","rows":120,"columns":["date","region","sales"]},"timestamp":"2026-10-26T10:30:02+00:00"}

data: {"session_id":"s-1","type":"final","step_id":null,"title":"任务完成","tool":null,"args":null,"status":"success","message":"任务已完成，共执行 1 个步骤","artifact":{"goal":"分析销售数据","completed_steps":["step-1"],"artifacts":[{"path":"data/sales.csv","rows":120}]},"timestamp":"2026-10-26T10:30:03+00:00"}

```

## 4. 数据模型对应关系

- `TaskRequest`：`POST /api/tasks` 请求体。
- `TaskAccepted`：`POST /api/tasks` 成功响应体。
- `Step`：计划中的单一步骤。
- `Plan`：计划级 JSON。
- `AgentEvent`：所有 SSE `data:` JSON 对象。
- `EventType` / `EventStatus`：事件类型和状态枚举。

实现位于 `backend/agent/schemas.py`，前端类型应与本契约保持一致。