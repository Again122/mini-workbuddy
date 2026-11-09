"""LLM client for MiniWorkBuddy.

The client supports a deterministic mock mode for local development and a real
OpenAI-compatible provider selected from .env for normal execution.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from json_repair import repair_json
from openai import AsyncOpenAI
from pydantic import ValidationError

from backend.agent.schemas import Plan
from backend.paths import env_file_path

MAX_PLAN_STEPS = 12
MAX_PLAN_FORMAT_ATTEMPTS = 2
DEFAULT_MAX_CONTEXT_CHARS = 12000
DEFAULT_TOTAL_TIMEOUT_SECONDS = 120.0
DEFAULT_MAX_ATTEMPTS = 5
PLAN_FORMAT_ERROR_MESSAGE = "AI 返回格式异常，请换个说法重试，或检查模型是否支持 JSON 模式。"
TRANSIENT_HTTP_STATUS_CODES = frozenset({408, 409, 425, 429, 500, 502, 503, 504})

logger = logging.getLogger(__name__)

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
    "list_files": "发现文件；args: path?, pattern?, recursive?, limit?。超过 10 个时只返回最新/匹配项。",
    "read_csv": "读取 CSV 摘要，返回列名、最多 5 行样本和总行数；args: path, preview_rows?。",
    "read_text": "按需读取文本；args: path, offset?, max_chars?。",
    "clean_data": "清洗 CSV；args: input_path?/input_step?, output_path?, dropna?, deduplicate?。",
    "compute_stats": "统计/分组聚合；args: input_path?/input_step?, columns?, metric?, group_by?, agg?, top_n?。",
    "make_chart": "生成独立 SVG；最终报告内图表不要使用，args: input_step?, chart_type?, x?, y?。",
    "render_report": "生成 HTML/Markdown 成品；args: title?, content?, format=html|markdown?, output_path?, chart_type?, chart_data?, input_steps?。",
    "export_zip": "打包产品；args: files?, output_path?, base_dir?。",
    "write_code_file": "危险操作：保存代码；args: path, content, language。代码任务必须使用。",
    "write_file": "危险操作：保存普通文本；args: path, content, mode?。",
}

_TOOL_LINES = "\n".join(f"- {name}: {description}" for name, description in TOOL_CATALOG.items())

SYSTEM_PROMPT = f"""你是 MiniWorkBuddy 的意图识别器和规划器。唯一输出必须是合法 JSON 对象；不得输出 Markdown、代码围栏、纯代码或解释。无论用户要求代码、文章还是数据任务，都必须把正文放入 JSON 字符串字段。

工具（仅可使用这些名称；args 必须是对象）：
{_TOOL_LINES}

模式规则：
- 闲聊/问候/身份/感谢/告别：is_chat=true，reply_content 非空，goal=""，steps=[]。
- 需要工具：is_chat=false，reply_content=null，生成 goal 和 1-{MAX_PLAN_STEPS} 个 steps。

硬规则：
1. step id 唯一，使用 step-1、step-2；tool 必须来自上方清单。
2. 只规划，不声称工具已经执行；不要虚构文件或列名。
3. 路径必须相对 workspace，禁止绝对路径和 ..。
4. 代码任务必须用 write_code_file：path 用正确扩展名，content 放完整可保存代码，language 写 html/css/javascript/python 等；代码不得出现在 JSON 外。
5. 攻略/文章/文案等非代码文本用 render_report，content 写完整正文，不得留空或占位。
6. 非数据任务禁止调用 read_csv、compute_stats、make_chart。
7. 报告需要图表时直接用 render_report(format=html, chart_type=bar|line, chart_data 或 input_steps)，不要先生成静态 SVG。
8. 历史上下文是压缩摘要；需要旧文件细节时必须按路径调用 read_csv 或 read_text 重新加载，不得猜测。
9. write_file 和 write_code_file 会触发用户确认。

唯一标准示例：
{{
  "is_chat": false,
  "reply_content": null,
  "goal": "分析销售数据并生成报告",
  "steps": [
    {{
      "id": "step-1",
      "title": "读取销售数据",
      "tool": "read_csv",
      "args": {{"path": "data/sales.csv"}},
      "reason": "获取列名、样本和总行数"
    }}
  ]
}}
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
        "title": "生成交互式图表报告",
        "tool": "render_report",
        "args": {
            "input_steps": ["step-3"],
            "format": "html",
            "chart_type": "bar",
            "chart_title": "各区域销售额",
            "output": "artifacts/sales_report.html",
        },
        "reason": "读取统计 CSV，并使用 ECharts 渲染带动画的柱状图报告",
    },
)


class LLMResponseError(RuntimeError):
    """Raised after all JSON or provider retry attempts are exhausted."""


class LLMPlanFormatError(LLMResponseError):
    """Raised when the model cannot produce a valid plan after format retries."""

    def __init__(self, detail: str = "") -> None:
        self.detail = detail[:2000]
        super().__init__(PLAN_FORMAT_ERROR_MESSAGE)


def _provider_status_code(exc: Exception) -> int | None:
    """Extract an HTTP status from OpenAI-compatible SDK exceptions."""

    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        return status_code
    response = getattr(exc, "response", None)
    response_status = getattr(response, "status_code", None)
    return response_status if isinstance(response_status, int) else None


def _is_transient_provider_error(exc: Exception) -> bool:
    status_code = _provider_status_code(exc)
    if status_code in TRANSIENT_HTTP_STATUS_CODES:
        return True
    return type(exc).__name__ in {
        "APIConnectionError",
        "APITimeoutError",
        "InternalServerError",
        "RateLimitError",
    }


def _retry_after_seconds(exc: Exception) -> float | None:
    """Read an optional Retry-After hint from a provider response."""

    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    raw_value = headers.get("retry-after")
    if raw_value is None:
        return None
    try:
        return max(0.0, float(raw_value))
    except (TypeError, ValueError):
        return None


def _transient_retry_delay(exc: Exception, attempt: int) -> float:
    """Use exponential backoff with jitter for overloaded providers."""

    hinted_delay = _retry_after_seconds(exc)
    if hinted_delay is not None:
        return min(30.0, hinted_delay)
    exponential_delay = min(20.0, 2.0 ** attempt)
    return exponential_delay + random.uniform(0.0, exponential_delay * 0.25)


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

    env_path = path or env_file_path()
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


def safe_parse_plan(raw_text: str) -> Plan:
    """Parse a model plan with strict JSON first and json-repair as fallback."""

    if not isinstance(raw_text, str) or not raw_text.strip():
        raise LLMPlanFormatError("empty model response")

    text = raw_text.strip()
    parse_error: Exception | None = None
    parsed: Any = None

    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        parse_error = exc

    if parsed is None:
        try:
            candidate = _extract_json_object(text)
        except Exception as exc:
            raise LLMPlanFormatError(str(exc)) from exc

        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, ValueError) as exc:
            parse_error = exc
            try:
                repaired = repair_json(candidate)
                parsed = json.loads(repaired)
            except Exception as repair_exc:
                raise LLMPlanFormatError(
                    f"{type(parse_error).__name__}: {parse_error}; "
                    f"repair failed: {type(repair_exc).__name__}: {repair_exc}"
                ) from repair_exc

    try:
        return Plan.model_validate(parsed)
    except ValidationError as exc:
        raise LLMPlanFormatError(f"plan validation failed: {exc}") from exc
    except Exception as exc:
        raise LLMPlanFormatError(
            f"plan parsing failed: {type(exc).__name__}: {exc}"
        ) from exc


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
            else int(os.getenv("LLM_MAX_ATTEMPTS", str(DEFAULT_MAX_ATTEMPTS)))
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
        self.request_usage: list[dict[str, Any]] = []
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

        usage = getattr(response, "usage", None)
        prompt_tokens = getattr(usage, "prompt_tokens", None)
        completion_tokens = getattr(usage, "completion_tokens", None)
        total_tokens = getattr(usage, "total_tokens", None)
        usage_record = {
            "model": self.model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        }
        self.request_usage.append(usage_record)
        logger.info(
            "LLM request usage model=%s prompt_tokens=%s completion_tokens=%s total_tokens=%s",
            self.model,
            prompt_tokens,
            completion_tokens,
            total_tokens,
        )
        try:
            print(
                f"[LLM] prompt_tokens={prompt_tokens} "
                f"completion_tokens={completion_tokens} total_tokens={total_tokens}",
                flush=True,
            )
        except Exception:
            pass

        content = response.choices[0].message.content
        if not isinstance(content, str) or not content.strip():
            raise LLMPlanFormatError("LLM 返回了空内容")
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
        last_status_code: int | None = None
        last_failure: Exception | None = None
        format_attempts = 0

        for attempt in range(1, self.max_attempts + 1):
            raw_response: str | None = None
            try:
                raw_response = await self._request_completion(messages)
                plan = safe_parse_plan(raw_response)

                if plan.is_chat:
                    return plan

                if not 1 <= len(plan.steps) <= MAX_PLAN_STEPS:
                    raise LLMPlanFormatError(
                        f"计划步数必须在 1 到 {MAX_PLAN_STEPS} 之间，实际为 {len(plan.steps)}"
                    )

                unknown_tools = [
                    step.tool for step in plan.steps if step.tool not in TOOL_CATALOG
                ]
                if unknown_tools:
                    raise LLMPlanFormatError(
                        f"计划包含未知工具：{', '.join(unknown_tools)}"
                    )
                return plan
            except asyncio.CancelledError:
                raise
            except LLMPlanFormatError as exc:
                last_failure = exc
                last_status_code = None
                last_error = f"{type(exc).__name__}: {exc.detail}"
                format_attempts += 1
                if format_attempts >= MAX_PLAN_FORMAT_ATTEMPTS:
                    raise LLMPlanFormatError(exc.detail) from exc

                if raw_response:
                    messages.append(
                        {"role": "assistant", "content": raw_response[:8000]}
                    )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "上一次响应不是合法的 Plan JSON。"
                            "你必须只输出一个 JSON 对象，严禁输出纯代码、Markdown 或解释。"
                            "如果用户要求生成代码，请在 JSON 的 steps[].args 中调用 "
                            "write_code_file，并把完整代码放入 args.content。"
                        ),
                    }
                )
                await asyncio.sleep(0.25 * format_attempts)
            except Exception as exc:
                last_failure = exc
                last_status_code = _provider_status_code(exc)
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt >= self.max_attempts:
                    break

                if _is_transient_provider_error(exc):
                    await asyncio.sleep(_transient_retry_delay(exc, attempt))
                else:
                    await asyncio.sleep(min(2.0, 0.4 * attempt))

        if isinstance(last_failure, LLMPlanFormatError):
            raise LLMPlanFormatError(last_failure.detail) from last_failure
        if last_status_code in {429, 500, 502, 503, 504}:
            raise LLMResponseError(
                f"大模型服务暂时不可用（HTTP {last_status_code}），"
                f"已自动重试 {self.max_attempts} 次。"
                "这通常表示模型提供方繁忙，不是公网隧道故障；"
                "请稍后重试，或在模型设置中切换其他提供商。"
            )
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
