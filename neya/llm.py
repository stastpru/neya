"""LLM-клиент: любой OpenAI-совместимый endpoint + ретраи + учёт токенов."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Sequence

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    RateLimitError,
)

from neya.config import get_settings

log = logging.getLogger(__name__)


@dataclass
class StreamToolCall:
    """Фрагменты tool-call из стрима, приведённые к форме openai: tc.function.name."""

    id: str = ""
    name: str = ""
    arguments: str = ""

    @property
    def function(self) -> "StreamToolCall":
        return self


@dataclass
class LLMResult:
    text: str = ""
    tool_calls: list[Any] = field(default_factory=list)
    raw_message: Any = None
    prompt_tokens: int = 0
    completion_tokens: int = 0


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self) -> None:
        settings = get_settings()
        self._settings = settings
        self._client = AsyncOpenAI(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key or "sk-no-key",
            timeout=settings.llm_timeout,
            max_retries=0,
        )
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.calls = 0
        # None = ещё не пробовали, False = провайдер не поддерживает stream_options
        self._usage_stream: bool | None = None

    async def chat(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        tool_choice: str | None = None,
    ) -> LLMResult:
        settings = self._settings
        kwargs: dict[str, Any] = {
            "model": model or settings.llm_model,
            "messages": messages,
            "max_tokens": max_tokens or settings.llm_max_tokens,
            "temperature": settings.llm_temperature if temperature is None else temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice or "auto"

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = await self._client.chat.completions.create(**kwargs)
                self.calls += 1
                usage = getattr(response, "usage", None)
                if usage:
                    self.total_prompt_tokens += usage.prompt_tokens or 0
                    self.total_completion_tokens += usage.completion_tokens or 0
                choice = response.choices[0].message
                return LLMResult(
                    text=(choice.content or "").strip(),
                    tool_calls=list(choice.tool_calls or []),
                    raw_message=choice,
                    prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                    completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
                )
            except (APITimeoutError, APIConnectionError, RateLimitError) as exc:
                last_error = exc
                delay = 1.5 * (2**attempt)
                log.warning("LLM недоступен (%s), повтор через %.1fs", type(exc).__name__, delay)
                await asyncio.sleep(delay)
            except APIStatusError as exc:
                last_error = exc
                if exc.status_code in (429, 500, 502, 503, 504):
                    await asyncio.sleep(1.5 * (2**attempt))
                    continue
                raise LLMError(f"LLM вернул {exc.status_code}: {exc.message}") from exc
            except Exception as exc:  # noqa: BLE001 — не роняем хендлер из-за LLM
                raise LLMError(str(exc)) from exc
        raise LLMError(f"LLM недоступен: {last_error}")

    async def complete(self, messages: list[dict], *, model: str | None = None, max_tokens: int = 300) -> str:
        result = await self.chat(messages, model=model or self._settings.summary_model, max_tokens=max_tokens, temperature=0.3)
        return result.text

    async def stream_chat(
        self,
        messages: list[dict],
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        tools: list[dict] | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        tool_choice: str | None = None,
    ) -> LLMResult:
        """Стриминг ответа. on_delta получает накопленный текст целиком.

        Токены считаем, если сервер отдаёт usage в потоке; используем
        include_usage один раз и при отказе провайдера молча работаем без него.
        """
        settings = self._settings
        kwargs: dict[str, Any] = {
            "model": model or settings.llm_model,
            "messages": messages,
            "max_tokens": max_tokens or settings.llm_max_tokens,
            "temperature": settings.llm_temperature if temperature is None else temperature,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice or "auto"

        last_error: Exception | None = None
        for attempt in range(3):
            parts: list[str] = []
            tool_acc: dict[int, dict] = {}
            prompt_tokens = 0
            completion_tokens = 0
            try:
                stream = await self._open_stream(kwargs)
                async for chunk in stream:
                    usage = getattr(chunk, "usage", None)
                    if usage:
                        prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
                        completion_tokens = getattr(usage, "completion_tokens", 0) or 0
                    choices = getattr(chunk, "choices", None) or []
                    if not choices:
                        continue
                    delta = getattr(choices[0], "delta", None)
                    if delta is None:
                        continue
                    content = getattr(delta, "content", None)
                    if content:
                        parts.append(content)
                        if on_delta is not None:
                            await on_delta("".join(parts))
                    for tc in getattr(delta, "tool_calls", None) or []:
                        slot = tool_acc.setdefault(
                            getattr(tc, "index", 0) or 0, {"id": "", "name": "", "arguments": ""}
                        )
                        if getattr(tc, "id", None):
                            slot["id"] = tc.id
                        fn = getattr(tc, "function", None)
                        if fn is not None:
                            if getattr(fn, "name", None):
                                slot["name"] = fn.name
                            if getattr(fn, "arguments", None):
                                slot["arguments"] += fn.arguments
                self.calls += 1
                self.total_prompt_tokens += prompt_tokens
                self.total_completion_tokens += completion_tokens
                return LLMResult(
                    text="".join(parts).strip(),
                    tool_calls=[StreamToolCall(**slot) for slot in tool_acc.values() if slot["name"]],
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )
            except (APITimeoutError, APIConnectionError, RateLimitError) as exc:
                last_error = exc
                delay = 1.5 * (2**attempt)
                log.warning("LLM stream недоступен (%s), повтор через %.1fs", type(exc).__name__, delay)
                await asyncio.sleep(delay)
            except APIStatusError as exc:
                last_error = exc
                if exc.status_code in (429, 500, 502, 503, 504):
                    await asyncio.sleep(1.5 * (2**attempt))
                    continue
                raise LLMError(f"LLM вернул {exc.status_code}: {exc.message}") from exc
            except LLMError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise LLMError(str(exc)) from exc
        raise LLMError(f"LLM недоступен: {last_error}")

    async def _open_stream(self, kwargs: dict):
        """Открыть стрим; include_usage включаем только если провайдер не против."""
        if self._usage_stream is not False:
            try:
                return await self._client.chat.completions.create(
                    stream_options={"include_usage": True}, **kwargs
                )
            except Exception:  # noqa: BLE001 — провайдер не знает stream_options
                self._usage_stream = False
        return await self._client.chat.completions.create(**kwargs)

    @property
    def usage_summary(self) -> dict:
        return {
            "calls": self.calls,
            "prompt_tokens": self.total_prompt_tokens,
            "completion_tokens": self.total_completion_tokens,
        }

    async def close(self) -> None:
        try:
            await self._client.close()
        except Exception:  # noqa: BLE001
            pass


_client: LLMClient | None = None


def get_llm() -> LLMClient:
    global _client
    if _client is None:
        _client = LLMClient()
    return _client


async def close_llm() -> None:
    global _client
    if _client is not None:
        await _client.close()
    _client = None


def cheap_messages(system: str, user: str) -> list[dict]:
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def openai_tools(schemas: Sequence[dict]) -> list[dict]:
    return [{"type": "function", "function": schema} for schema in schemas]
