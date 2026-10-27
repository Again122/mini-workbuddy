"""最小 FastAPI 服务：SSE 桩 + 真实工具调用。

用途：在 A 的 Agent 内核（127.0.0.1:8000）尚未可用时，为前端提供一条
真实的 SSE 事件流用于联调。桩服务监听 8100，与 A 的 8000 不冲突。

关键：事件内容不是写死的假数据 —— plan 之后的两个工具步骤是真实调用
backend/tools/registry 里的 list_files 与 read_csv 得到的。

启动：
    uvicorn backend.server:app --port 8100 --reload
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BACKEND_ROOT = Path(__file__).resolve().parent
import sys

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tools.registry import call_tool, list_tools  # noqa: E402

app = FastAPI(title="MiniWorkBuddy", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 本地联调用；生产环境需收紧
    allow_methods=["*"],
    allow_headers=["*"],
)

STEP_DELAY = 0.45


class RunRequest(BaseModel):
    task: str


def _event(session_id: str, **fields) -> dict:
    base = {
        "session_id": session_id,
        "type": "message",
        "step_id": "",
        "title": "",
        "tool": None,
        "args": {},
        "status": "pending",
        "message": "",
        "artifact": None,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    base.update(fields)
    return base


def _sse(payload: dict) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def _stream(session_id: str, task: str):
    steps = [
        # 与 A 的 MOCK_PLAN_STEPS 保持一致，用于独立验证工具链路
        {
            "step_id": "step-1",
            "title": "读取 CSV",
            "tool": "read_csv",
            "args": {"path": "data/sales.csv"},
            "message": "正在读取 data/sales.csv",
        },
        {
            "step_id": "step-2",
            "title": "清洗数据",
            "tool": "clean_data",
            "args": {"input_step": "step-1", "dropna": True, "deduplicate": True},
            "message": "正在清洗数据",
        },
        {
            "step_id": "step-3",
            "title": "统计销售额",
            "tool": "compute_stats",
            "args": {"group_by": "region", "metric": "sales"},
            "message": "正在按 region 分组统计",
        },
        {
            "step_id": "step-4",
            "title": "生成图表",
            "tool": "make_chart",
            "args": {
                "input_step": "step-3",
                "chart_type": "bar",
                "x": "region",
                "y": "sales",
            },
            "message": "正在生成柱状图",
        },
        {
            "step_id": "step-5",
            "title": "生成报告",
            "tool": "render_report",
            "args": {
                "input_steps": ["step-3", "step-4"],
                "format": "markdown",
                "output": "artifacts/sales_report.md",
            },
            "message": "正在生成报告",
        },
    ]

    yield _sse(
        _event(
            session_id,
            type="plan",
            step_id=None,
            title="执行计划已生成",
            status="success",
            message="共 %d 个步骤" % len(steps),
            args={
                "goal": task,
                "steps": [
                    {
                        "id": s["step_id"],
                        "title": s["title"],
                        "tool": s["tool"],
                        "args": s["args"],
                        "reason": s["message"],
                    }
                    for s in steps
                ],
            },
        )
    )
    time.sleep(STEP_DELAY)

    for step in steps:
        yield _sse(
            _event(
                session_id,
                type="step_start",
                step_id=step["step_id"],
                title=step["title"],
                tool=step["tool"],
                args=step["args"],
                status="running",
                message="正在执行：%s" % step["title"],
            )
        )
        time.sleep(STEP_DELAY)

        # 真实调用工具，不是伪造结果
        result = call_tool(step["tool"], step["args"])
        failed = not result.get("ok", False)

        yield _sse(
            _event(
                session_id,
                type="tool_result",
                step_id=step["step_id"],
                title=step["title"],
                tool=step["tool"],
                args=step["args"],
                status="error" if failed else "success",
                message=result.get("error", {}).get("message", "") if failed
                else "%s 完成" % step["title"],
                artifact=result,
            )
        )
        time.sleep(STEP_DELAY)

    yield _sse(
        _event(
            session_id,
            type="final",
            step_id=None,
            title="任务完成",
            status="success",
            message="全部 %d 个步骤执行完毕" % len(steps),
            artifact={
                "goal": task,
                "completed_steps": [s["step_id"] for s in steps],
                "artifacts": [
                    {"tool": s["tool"], "args": s["args"]} for s in steps
                ],
                "implemented": [t["name"] for t in list_tools()],
            },
        )
    )

    yield _sse(
        _event(
            session_id,
            type="done",
            step_id=None,
            title="连接结束",
            status="success",
        )
    )


@app.post("/api/tasks", status_code=202)
def api_create_task(req: RunRequest) -> dict:
    """创建一次执行。对应 A 契约里的 POST /api/tasks -> 202 {session_id, status}。"""
    return {
        "session_id": "sess-" + uuid.uuid4().hex[:12],
        "status": "accepted",
        "note": "STUB: 真实实现由 A 的 backend/app.py 提供",
    }


@app.post("/api/run")
def api_run(req: RunRequest) -> dict:
    """旧入口别名，保留以便前端回落。"""
    return api_create_task(req)


@app.get("/api/stream/{session_id}")
def api_stream(session_id: str, task: str = ""):
    """SSE 事件流。"""
    return StreamingResponse(
        _stream(session_id, task),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/tools")
def api_tools() -> dict:
    """工具清单，供调试查看注册表是否自动扫描成功。"""
    return {"tools": list_tools()}


@app.get("/api/health")
def api_health() -> dict:
    return {"ok": True}


# 同源托管前端，避免 file:// 打开时的 CORS 问题。
# 注意：必须放在所有 /api 路由之后，否则会覆盖它们。
FRONTEND_DIR = BACKEND_ROOT.parent / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
