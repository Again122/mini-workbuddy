# MiniWorkBuddy A 角色技术报告素材

## 1. 架构设计

MiniWorkBuddy 的执行内核采用手写的 **Planner → Executor → Observer → Replanner** 闭环，不使用 LangChain、AutoGen、CrewAI、LlamaIndex 等 Agent 框架。

```text
用户任务 / 历史 Trace
        │
        ▼
   Planner（LLM）
        │  Plan(goal, steps[])
        ▼
   Executor（真实工具优先 / Mock 兜底）
        │  Artifact / Error
        ▼
   Observer
   ├─ 生成 SSE 事件
   ├─ 更新 history
   └─ 追加 trace.jsonl
        │
        ├─ 成功 → 下一步骤 / final
        ├─ 危险工具 → need_confirm → Future 挂起
        └─ 失败 → replan → 重新进入 Planner
```

核心设计特点：

- `AgentLoop` 是一个异步生成器，直接 `yield` 结构化 `AgentEvent`，SSE 层只负责序列化和推送。
- 每一步都显式经过 `step_start → 执行 → tool_result`，不存在隐式黑盒调度。
- 工具缺失时逐工具回退 Mock；真实工具存在时优先执行真实实现。
- 事件、Observation、确认状态与轮次状态统一进入 JSONL trace，为多轮对话和故障恢复提供依据。
- 内存会话负责实时 Future/Event 控制，磁盘 trace 负责跨进程恢复和完整历史查询。

## 2. 技术亮点

### 2.1 纯手写状态机

主循环维护显式状态：

- `pending_steps`：待执行步骤队列。
- `completed_ids`：已成功步骤集合，防止重规划重复执行。
- `history`：用户任务、计划、工具结果和重规划记录。
- `execution_attempts`：总执行尝试次数。
- `replan_attempts`：失败后的重规划次数。
- `artifacts`：最终成品汇总。

所有状态转移都由代码直接控制，没有框架注册器、隐式回调链或自动 Agent 调度器。

### 2.2 危险操作挂起与唤醒

危险工具（如 `write_file`、`write_code_file`）不会直接执行：

1. 主循环先在 `SessionManager` 注册一个 `asyncio.Future[bool]`。
2. 发送 `need_confirm` 事件，然后 `await future` 挂起当前会话。
3. 前端调用 `POST /api/confirm/{session_id}/{step_id}`。
4. API 将确认结果写入 Future，主循环被唤醒。
5. 拒绝时发送 `tool_result(skipped)` 和 `final(skipped)`；批准后继续执行。

该方案将 HTTP 请求和后台 Agent 任务通过事件循环解耦，不需要轮询、线程锁或额外消息队列。

### 2.3 多轮记忆与 Trace 持久化

- 每个事件和关键状态以单行 JSON 追加到 `backend/workspace/sessions/{session_id}/trace.jsonl`。
- 状态记录包括 `turn_started`、`confirmation_resolved`、`turn_finished`。
- 多轮任务启动时读取 trace，提取历史任务、计划、工具 Observation、最终结果和确认状态。
- 历史按字符预算从新到旧保留，默认 12000 字符，避免 Prompt 无限增长。
- 即使内存会话丢失，只要 trace 文件存在，仍可使用原 `session_id` 继续任务。

## 3. 防死循环机制

代码采用多层硬限制：

- `MAX_STEPS = 12`：全部轮次累计执行尝试最多 12 次，重规划后的步骤同样计入。
- `MAX_REPLANS = 2`：工具失败后最多重新规划 2 次。
- Planner 输出必须为 1 到 12 个步骤，LLM 客户端和主循环都会校验。
- 重规划结果会移除 `completed_ids` 中的成功步骤，避免原地打转。
- 重规划没有产生可执行步骤时立即以 `error` 终止。
- 达到最大步数或最大重规划次数时显式发送终态事件，不依赖异常退出。
- LLM 单次请求默认 60 秒超时，整次规划默认 120 秒总超时。

## 4. 安全机制

### 4.1 工具路径沙箱

- 所有路径参数以 `backend/workspace/` 为根目录。
- 拒绝绝对路径、Windows 盘符、空字符和任何包含 `..` 的路径段。
- 使用 `Path.resolve()` 消除 symlink 后，再通过 `is_relative_to()` 校验仍在 workspace 内。
- 危险工具执行前必须经过用户确认。

### 4.2 成品预览与下载沙箱

允许的根目录仅包括：

- `backend/workspace/sessions/{session_id}/`
- `backend/workspace/output/{session_id}/`
- `backend/workspace/output/`

预览与下载共用同一路径解析器；文件解析后再次检查根目录归属，并且只允许普通文件。目录、设备文件、路径穿越和 symlink 越界均被拒绝。

### 4.3 异常与超时边界

- `AgentLoop.run()` 外层统一捕获未预期异常，转成结构化 `error` 事件。
- `SessionManager` 再提供一层后台任务异常保护，防止异常逃逸到 uvicorn。
- FastAPI 注册全局异常处理器，未捕获 API 异常返回统一 JSON 500。
- LLM 使用 SDK 超时、`asyncio.wait_for` 单次硬超时和规划总超时三层保护。

## 5. 核心代码片段

以下为 `backend/agent/loop.py` 第 117–136 行的原始核心摘录，共 20 行，展示循环边界、最大步数保护、执行事件和危险操作挂起入口：

```python
while pending_steps:
    step = pending_steps.pop(0)
    if step.id in completed_ids:
        continue
    if execution_attempts >= self._max_steps:
        yield self._error_event(
            session_id,
            f"执行次数达到最大限制 {self._max_steps}",
            step=step,
        )
        return
    execution_attempts += 1
    yield self._step_start_event(session_id, step)
    if is_dangerous_tool(step.tool):
        decision = (
            confirmation_requester(step)
            if confirmation_requester is not None
            else None
        )
        yield self._need_confirm_event(session_id, step)
```

执行、Observation 记录、失败重规划与成品汇总继续位于同一 `while pending_steps` 循环的后续约 170 行中。
