"""LLM client for MiniWorkBuddy.

The client supports a deterministic mock mode for local development and a real
OpenAI-compatible provider selected from .env for normal execution.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from openai import AsyncOpenAI

from backend.agent.schemas import Plan


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MAX_PLAN_STEPS = 12
DEFAULT_MAX_CONTEXT_CHARS = 12000
DEFAULT_TOTAL_TIMEOUT_SECONDS = 120.0

MODEL_PROVIDERS: dict[str, dict[str, Any]] = {
    "deepseek": {
        "label": "DeepSeek (深度求索)",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "requires_api_key": True,
    },
    "moonshot": {
        "label": "Moonshot (月之暗面/Kimi)",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
        "requires_api_key": True,
    },
    "zhipu": {
        "label": "Zhipu (智谱GLM)",
        "base_url": "https://open.bigmodel.cn/api/paas/v4/",
        "model": "glm-4",
        "requires_api_key": True,
    },
    "aliyun": {
        "label": "Aliyun (阿里通义千问)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-max",
        "requires_api_key": True,
    },
    "baichuan": {
        "label": "Baichuan (百川智能)",
        "base_url": "https://api.baichuan-ai.com/v1",
        "model": "Baichuan4",
        "requires_api_key": True,
    },
    "siliconflow": {
        "label": "SiliconFlow (硅基流动)",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-7B-Instruct",
        "requires_api_key": True,
    },
    "ollama": {
        "label": "Ollama (本地开源模型)",
        "base_url": "http://localhost:11434/v1",
        "model": "qwen2.5",
        "requires_api_key": False,
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "requires_api_key": True,
    },
}


def get_provider_config(provider: str | None) -> dict[str, Any] | None:
    """Return provider defaults using a case-insensitive provider id."""

    if not provider:
        return None
    return MODEL_PROVIDERS.get(provider.strip().lower())

TOOL_CATALOG: dict[str, str] = {
    "list_files": "列出工作区文件。args 示例：{\"path\":\"data\",\"recursive\":false,\"pattern\":\"*.csv\"}",
    "read_csv": "读取 CSV 摘要。args 示例：{\"path\":\"data/sales.csv\"}",
    "read_text": "读取文本文件。args 示例：{\"path\":\"data/notes.txt\",\"max_chars\":20000}",
    "clean_data": "清洗 CSV。args 示例：{\"input_step\":\"step-1\",\"dropna\":true,\"deduplicate\":true}",
    "compute_stats": "数值统计与分组聚合。args 示例：{\"input_step\":\"step-2\",\"group_by\":\"region\",\"metric\":\"sales\"}",
    "make_chart": "生成 SVG 图表。args 示例：{\"input_step\":\"step-3\",\"chart_type\":\"bar\",\"x\":\"region\",\"y\":\"sales\"}",
    "render_report": "生成 HTML/Markdown 成品。纯文本创作必须把完整正文放入 content。args 示例：{\"title\":\"北京旅游攻略\",\"content\":\"完整攻略正文\",\"format\":\"html\",\"output_path\":\"output/beijing_guide.html\"}",
    "export_zip": "打包产物为 ZIP。args 示例：{\"files\":[\"output/report.html\"],\"output_path\":\"output/bundle.zip\"}",
    "write_file": "写入文本文件，执行前会请求用户确认。args 示例：{\"path\":\"output/report.md\",\"content\":\"# 报告\"}",
}

_TOOL_LINES = "\n".join(
    f"- {name}: {description}" for name, description in TOOL_CATALOG.items()
)

SYSTEM_PROMPT = f"""你是 MiniWorkBuddy 的意图识别器与规划器。请先判断用户输入是“闲聊”还是“执行任务”。

可用工具（任务模式只能使用以下工具名）：
{_TOOL_LINES}

输出必须是一个 JSON 对象，不得包含 Markdown、代码围栏、解释或任何额外文本。

如果用户输入的是闲聊、问候、身份询问、感谢、告别，或与执行任务无关的内容：
- 不要生成步骤。
- 直接回复一段友好、简洁的文本。
- 返回 is_chat: true 和 reply_content。

闲聊输出结构：
{{
  "is_chat": true,
  "reply_content": "你的回复",
  "goal": "",
  "steps": []
}}

如果用户输入的是需要工具执行的任务：
- 返回 is_chat: false。
- 生成 goal 和 steps。

任务输出结构：
{{
  "is_chat": false,
  "reply_content": null,
  "goal": "任务目标",
  "steps": [
    {{
      "id": "step-1",
      "title": "步骤名称",
      "tool": "read_csv",
      "args": {{"path": "data/sales.csv"}},
      "reason": "执行该步骤的原因"
    }}
  ]
}}

约束：
1. is_chat 为 false 时，steps 数量必须在 1 到 {MAX_PLAN_STEPS} 之间。
2. is_chat 为 true 时，steps 必须为空数组，reply_content 必须非空。
3. step id 必须唯一并使用 step-1、step-2 这样的格式。
4. tool 必须是上方清单中的工具名，args 必须是 JSON 对象。
5. 文件路径必须位于工作区内，不得使用 ../ 或绝对路径。
6. 不要虚构不存在的文件，也不要输出契约以外的字段。
7. 只规划任务，不要声称已经执行工具。
8. write_file 属于危险操作，执行前必须由用户确认。
9. 纯文本生成任务强限制：如果用户要求“写攻略”“写文章”“写一段代码”“写文案”“写方案”等不需要读取数据文件的任务，绝对不要调用 read_csv、compute_stats、make_chart。
10. 对于纯文本生成任务，你必须亲自生成完整正文，并把正文直接写入工具参数。优先使用 render_report，参数必须包含 title、content、format、output_path；其中 content 是最终成品正文，不得为空、不得写占位内容、不得依赖工具自动补全；content 使用纯文本或 Markdown 文本，不要包含 <html>、<body> 等文档骨架。也可以使用 write_file，将正文放入 content，并指定 .html 或 .md 的 path。
11. 纯文本生成任务只规划 1 个交付步骤；render_report 的 content 应包含完整的攻略、文章、代码或文案正文。
"""

MOCK_PLAN_STEPS: tuple[dict[str, Any], ...] = (
    {
        "id": "step-1",
        "title": "读取 CSV",
        "tool": "read_csv",
        "args": {"path": "data/sales.csv"},
        "reason": "获取后续清洗、统计和图表所需的基础数据",
    },
    {
        "id": "step-2",
        "title": "清洗数据",
        "tool": "clean_data",
        "args": {"input_step": "step-1", "dropna": True, "deduplicate": True},
        "reason": "移除缺失值和重复记录，保证统计结果可靠",
    },
    {
        "id": "step-3",
        "title": "统计销售额",
        "tool": "compute_stats",
        "args": {
            "input_step": "step-2",
            "group_by": "region",
            "metric": "sales",
        },
        "reason": "按区域汇总销售额，形成可展示的数据结论",
    },
    {
        "id": "step-4",
        "title": "生成图表",
        "tool": "make_chart",
        "args": {"input_step": "step-3", "chart_type": "bar", "x": "region", "y": "sales"},
        "reason": "将区域销售额对比转换为直观的图表",
    },
    {
        "id": "step-5",
        "title": "生成报告",
        "tool": "render_report",
        "args": {
            "input_steps": ["step-3", "step-4"],
            "format": "html",
            "output": "artifacts/sales_report.html",
        },
        "reason": "汇总分析结论和图表，交付最终报告",
    },
)


class LLMResponseError(RuntimeError):
    """Raised after all JSON or provider retry attempts are exhausted."""


def _mock_chat_reply(text: str) -> str | None:
    normalized = re.sub(r"\s+", "", text.strip().lower())
    if not normalized:
        return None

    identity = re.compile(r"^(你是谁|你叫什么|你能做什么|介绍一下你自己|whoareyou|whatcanyoudo)[?？!！。,.，]*$")
    greeting = re.compile(r"^(你好|您好|嗨|哈喽|hi|hello|hey|早上好|下午好|晚上好)[!！。,.，?？~～]*$")
    thanks = re.compile(r"^(谢谢|感谢|多谢|thanks|thankyou)[!！。,.，?？~～]*$")
    farewell = re.compile(r"^(再见|拜拜|bye|goodbye)[!！。,.，?？~～]*$")

    if identity.match(normalized):
        return "我是 MiniWorkBuddy，一个可以规划并执行数据处理、统计分析、图表生成和报告输出的 AI 工作助手。"
    if greeting.match(normalized):
        return "你好！我是 MiniWorkBuddy。你可以让我读取数据、分析统计、生成图表或输出报告。"
    if thanks.match(normalized):
        return "不客气！如果有新的数据处理或报告任务，随时告诉我。"
    if farewell.match(normalized):
        return "再见，期待下次继续帮你完成任务。"
    return None


def build_mock_plan(goal: str) -> dict[str, Any]:
    """Build a deterministic task plan or a local mock conversational reply."""

    chat_reply = _mock_chat_reply(goal)
    if chat_reply is not None:
        return {
            "is_chat": True,
            "reply_content": chat_reply,
            "goal": "",
            "steps": [],
        }

    return {
        "is_chat": False,
        "reply_content": None,
        "goal": goal,
        "steps": deepcopy(list(MOCK_PLAN_STEPS)),
    }


def _load_dotenv(path: Path | None = None) -> None:
    """Load simple KEY=VALUE entries without overriding process environment."""

    env_path = path or PROJECT_ROOT / ".env"
    if not env_path.is_file():
        return

    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def _extract_json_object(text: str) -> str:
    """Strip ```json fences and surrounding prose, returning one JSON object."""

    candidate = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", candidate, re.IGNORECASE | re.DOTALL)
    if fenced:
        candidate = fenced.group(1).strip()

    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end < start:
        raise ValueError("LLM response does not contain a JSON object")
    return candidate[start : end + 1]

class LLMClient:
    """OpenAI-compatible planner with deterministic mock mode."""

    def __init__(
        self,
        mock: bool | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        model_name: str | None = None,
        provider: str | None = None,
        timeout: float | None = None,
        total_timeout: float | None = None,
        max_attempts: int | None = None,
        max_context_chars: int | None = None,
        openai_client: AsyncOpenAI | Any | None = None,
    ) -> None:
        _load_dotenv()

        if mock is None:
            mock = os.getenv("LLM_MOCK", "").strip() == "1"
        self.mock = mock

        provider_id = (provider or os.getenv("LLM_PROVIDER", "")).strip().lower()
        provider_config = get_provider_config(provider_id)
        if provider_id and provider_config is None:
            raise ValueError(f"不支持的模型提供商：{provider_id}")

        self.provider = provider_id or None
        explicit_model = (model_name or model or "").strip()
        env_base_url = os.getenv("OPENAI_BASE_URL", "").strip()
        env_model = os.getenv("OPENAI_MODEL", "").strip()
        explicit_base_url = (base_url or "").strip()

        if provider_config is not None:
            self.base_url = explicit_base_url or provider_config["base_url"]
            self.model = explicit_model or provider_config["model"]
            self.requires_api_key = bool(provider_config["requires_api_key"])
        else:
            self.base_url = explicit_base_url or env_base_url
            self.model = explicit_model or env_model or "deepseek-chat"
            self.requires_api_key = True

        is_local_endpoint = any(
            host in self.base_url for host in ("localhost", "127.0.0.1", "0.0.0.0")
        )
        self.allow_empty_api_key = (not self.requires_api_key) or is_local_endpoint
        raw_api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        self.api_key = raw_api_key.strip()

        configured_timeout = (
            timeout
            if timeout is not None
            else float(os.getenv("OPENAI_TIMEOUT_SECONDS", "60"))
        )
        self.timeout = max(1.0, configured_timeout)
        configured_attempts = (
            max_attempts
            if max_attempts is not None
            else int(os.getenv("LLM_MAX_ATTEMPTS", "3"))
        )
        self.max_attempts = max(1, configured_attempts)
        configured_total_timeout = (
            total_timeout
            if total_timeout is not None
            else float(
                os.getenv(
                    "LLM_TOTAL_TIMEOUT_SECONDS",
                    str(DEFAULT_TOTAL_TIMEOUT_SECONDS),
                )
            )
        )
        self.total_timeout = max(self.timeout, configured_total_timeout)
        configured_context = (
            max_context_chars
            if max_context_chars is not None
            else int(
                os.getenv(
                    "LLM_MAX_CONTEXT_CHARS",
                    str(DEFAULT_MAX_CONTEXT_CHARS),
                )
            )
        )
        self.max_context_chars = max(2000, configured_context)

        self._client = openai_client
        self._client_error: RuntimeError | None = None
        if not self.mock and self._client is None:
            try:
                self._client = self._create_openai_client()
            except RuntimeError as exc:
                # BYOK can supply credentials per request; do not block app startup.
                self._client_error = exc

    def _create_openai_client(self) -> AsyncOpenAI:
        if not self.api_key and not self.allow_empty_api_key:
            raise RuntimeError("缺少 API Key，无法调用该模型提供商")

        client_options: dict[str, Any] = {
            "api_key": self.api_key or "ollama-local",
            "timeout": self.timeout,
            "max_retries": 0,
        }
        if self.base_url:
            client_options["base_url"] = self.base_url
        return AsyncOpenAI(**client_options)

    @staticmethod
    def _format_history_context(
        history: list[dict[str, Any]],
        max_chars: int,
    ) -> str:
        selected: list[str] = []
        used = 0

        for entry in reversed(history):
            serialized = json.dumps(entry, ensure_ascii=False, default=str)
            if used + len(serialized) > max_chars:
                if not selected:
                    selected.append(serialized[:max_chars] + "…[truncated]")
                break
            selected.append(serialized)
            used += len(serialized)

        return "\n".join(reversed(selected))

    def _build_messages(
        self,
        goal: str,
        history: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        if history:
            context_budget = max(1000, self.max_context_chars - len(goal) - 500)
            context = self._format_history_context(history, context_budget)
            user_content = (
                "这是之前的执行记录，现在用户基于此提出了新任务：\n"
                f"{goal}\n\n之前的执行记录（从旧到新，已按长度截断）：\n{context}"
            )
        else:
            user_content = f"当前任务：\n{goal}"

        return [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]

    async def _request_completion(self, messages: list[dict[str, Any]]) -> str:
        if self._client is None:
            if self._client_error is not None:
                raise self._client_error
            raise RuntimeError("LLM 客户端尚未初始化")

        try:
            response = await asyncio.wait_for(
                self._client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    temperature=0.1,
                    max_tokens=4096,
                    response_format={"type": "json_object"},
                ),
                timeout=self.timeout,
            )
        except asyncio.TimeoutError as exc:
            raise LLMResponseError(
                f"LLM 请求超时（{self.timeout:g} 秒）"
            ) from exc

        content = response.choices[0].message.content
        if not isinstance(content, str) or not content.strip():
            raise LLMResponseError("LLM 返回了空内容")
        return content

    async def complete(
        self,
        prompt: str,
        history: list[dict[str, Any]] | None = None,
    ) -> str:
        """Return a raw planning response, useful for diagnostics and tests."""

        if self.mock:
            return json.dumps(build_mock_plan(prompt), ensure_ascii=False)
        return await self._request_completion(self._build_messages(prompt, history))

    async def _generate_real_plan(
        self,
        goal: str,
        history: list[dict[str, Any]] | None = None,
    ) -> Plan:
        messages = self._build_messages(goal, history)
        last_error = "unknown error"

        for attempt in range(1, self.max_attempts + 1):
            raw_response: str | None = None
            try:
                raw_response = await self._request_completion(messages)
                cleaned = _extract_json_object(raw_response)
                plan = Plan.model_validate_json(cleaned)

                if plan.is_chat:
                    return plan

                if not 1 <= len(plan.steps) <= MAX_PLAN_STEPS:
                    raise ValueError(
                        f"计划步数必须在 1 到 {MAX_PLAN_STEPS} 之间，实际为 {len(plan.steps)}"
                    )

                unknown_tools = [
                    step.tool for step in plan.steps if step.tool not in TOOL_CATALOG
                ]
                if unknown_tools:
                    raise ValueError(f"计划包含未知工具：{', '.join(unknown_tools)}")
                return plan
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt >= self.max_attempts:
                    break

                if raw_response:
                    messages.append(
                        {"role": "assistant", "content": raw_response[:6000]}
                    )
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"上一次响应未通过 JSON 校验：{last_error}\n"
                                "请只返回修正后的 JSON 对象，不要包含 Markdown 或解释。"
                            ),
                        }
                    )
                else:
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"上一次调用失败：{last_error}\n"
                                "请严格按系统提示返回一个合法 JSON 计划。"
                            ),
                        }
                    )
                await asyncio.sleep(min(2.0, 0.4 * attempt))

        raise LLMResponseError(
            f"LLM 计划生成失败，已尝试 {self.max_attempts} 次；最后错误：{last_error}"
        )

    async def generate_plan(
        self,
        goal: str,
        history: list[dict[str, Any]] | None = None,
    ) -> Plan:
        """Generate and validate a typed plan."""

        if self.mock:
            return Plan.model_validate(build_mock_plan(goal))
        try:
            return await asyncio.wait_for(
                self._generate_real_plan(goal, history),
                timeout=self.total_timeout,
            )
        except asyncio.TimeoutError as exc:
            raise LLMResponseError(
                f"LLM 规划总超时（{self.total_timeout:g} 秒）"
            ) from exc

    async def plan(
        self,
        goal: str,
        history: list[dict[str, Any]] | None = None,
    ) -> Plan:
        """Alias for callers that prefer the shorter planning method name."""

        return await self.generate_plan(goal, history)