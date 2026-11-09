# MiniWorkBuddy

MiniWorkBuddy 是一个纯手写 Planner → Executor → Observer → Replanner 闭环的智能工作助手。后端使用 FastAPI + uvicorn，前端为原生 HTML/CSS/JavaScript，不依赖 LangChain、AutoGen 等 Agent 框架。

## 功能

- BYOK 模型设置：DeepSeek、Moonshot、Zhipu、Aliyun、Baichuan、SiliconFlow、Ollama、OpenAI
- 真实 OpenAI 兼容模型规划与 Mock 规划
- 真实工具注册表优先、逐工具 Mock 兜底
- SSE 实时事件流
- 危险操作确认与挂起
- 工具失败重规划
- JSONL Trace 持久化与多轮对话
- HTML/SVG/CSV/ZIP 成品预览与下载

## 启动

```powershell
$env:LLM_MOCK='1'  # 本地稳定联调
.\.venv\Scripts\uvicorn.exe backend.app:app --host 127.0.0.1 --port 8000
```

浏览器打开：

```text
http://127.0.0.1:8000/
```

使用真实 DeepSeek：

```powershell
$env:LLM_MOCK='0'
.\.venv\Scripts\uvicorn.exe backend.app:app --host 127.0.0.1 --port 8000
```

服务端默认模型参数从项目根目录 `.env` 读取：`OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL`。也可以在前端「模型设置」中选择提供商并填写自己的 API Key；Ollama 通常无需 Key。

> `backend/server.py` 仅用于前端和工具的独立联调桩，不是最终 Agent 服务。最终服务必须使用 `backend.app:app`。


## 桌面应用版

桌面版使用 pywebview 打开原生窗口，并在后台线程启动同一个 FastAPI 应用，用户不需要手动执行 uvicorn 命令。

开发模式运行：

```powershell
.\.venv\Scripts\python.exe desktop_app.py
```

桌面版固定连接：

```text
http://127.0.0.1:8000/
```

模型 API Key、Base URL 和模型名仍在页面右上角“模型设置”中填写。桌面版运行数据保存在：

```text
%LOCALAPPDATA%\MiniWorkBuddy\
```

其中包括可持久化的 `workspace/`、Session、报告、Trace 和 `.env`。

### 打包 Windows EXE

双击运行：

```text
build_exe.bat
```

脚本会安装 `backend\requirements.txt` 和 `desktop_requirements.txt`，然后执行 PyInstaller。产物位于：

```text
dist\MiniWorkBuddy.exe
```

打包命令会包含：

- `frontend/` 静态页面
- `backend/` Python 包和样例数据
- `.env.example`
- pywebview 与 uvicorn 的动态依赖

不会把开发机的 `.env` 或真实 API Key 打进 EXE。首次启动时会把 `.env.example` 复制到 `%LOCALAPPDATA%\MiniWorkBuddy\.env`，并复制样例 CSV 到用户 workspace。

### 资源路径

开发环境从仓库根目录加载 `frontend/`；PyInstaller onefile 环境通过 `sys._MEIPASS` 加载。报告和 Session 不写入 `_MEIPASS` 临时目录，而是写入 `%LOCALAPPDATA%\MiniWorkBuddy\workspace`，避免程序退出后丢失。

关闭桌面窗口时会触发 `uvicorn.Server.should_exit`，等待后台线程安全结束；启动或关闭异常会写入 `%LOCALAPPDATA%\MiniWorkBuddy\desktop.log` 并显示错误对话框。

## 主要接口

- `POST /api/tasks`
- `GET /api/stream/{session_id}`
- `POST /api/confirm/{session_id}/{step_id}`
- `GET /api/sessions/{session_id}`
- `GET /api/artifacts/{session_id}/{filename}`
- `GET /api/download/{session_id}/{filename}`

详细契约见 `docs/contract.md`，工具说明见 `docs/tools.md`。

## 安装后端依赖

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

## Cloudflare Pages 静态前端

Cloudflare Pages 只部署 `frontend/` 静态资源，不应安装 Python 后端依赖：

```text
Framework preset: None
Root directory: frontend
Build command: echo "No build required"
Build output directory: .
Deploy command: 留空
```

Pages 部署只提供前端页面，任务执行、SSE、模型调用和成品下载仍需要单独的 FastAPI 后端。

### Cloudflare Worker 静态资源模式

如果 Cloudflare 中创建的是 Worker 项目，而不是 Pages 项目，使用仓库根目录的 `wrangler.toml`：

```text
Root directory: /
Build command: echo "No build required"
Deploy command: npx wrangler deploy
Build variables:
  SKIP_DEPENDENCY_INSTALL=1
```

`wrangler.toml` 将 `frontend/` 作为静态资源目录，入口为 `cloudflare/worker.js`。该模式同样只托管前端页面，不运行 FastAPI 后端。