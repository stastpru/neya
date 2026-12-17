"""Ядро агента: собрать контекст → дать модели инструменты → вернуть ответ.

Токен-бюджет:
* история ограничена HISTORY_MAX_MESSAGES и CONTEXT_CHAR_BUDGET;
* память — не больше нескольких коротких фактов;
* инструментов не больше MAX_TOOL_ROUNDS кругов, аргументы/результаты обрезаются;
* в режиме комментария история короче (COMMENT_HISTORY_MESSAGES), инструменты не подключаются.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from neya.db import repo
from neya.config import get_settings
from neya.llm import LLMClient, LLMError, get_llm, openai_tools
from neya.memory import gather_memories
from neya.prompt import build_system_prompt, build_user_message
from neya.skills import registry
from neya.skills.base import SkillContext

log = logging.getLogger(__name__)

# колбэк стриминга: получает накопленный текст ответа целиком
OnDelta = Callable[[str], Awaitable[None]]

MAX_TOOL_ROUNDS = 3
MAX_USER_CHARS = 500
MAX_ASSISTANT_CHARS = 600
FALLBACK_TEXT = "Я зависла на секунду — повтори, пожалуйста."


@dataclass
class AgentRequest:
    chat_id: int
    text: str
    user_id: int | None = None
    chat_kind: str = "private"
    chat_title: str | None = None
    username: str | None = None
    speaker: str | None = None
    reply_to: str | None = None
    mode: str = "private"  # private | group | comment
    is_admin: bool = False
    extra_persona: str | None = None
    use_history: bool = True
    use_tools: bool = True
    # что положить в историю именно за этот ход (по умолчанию — сам текст запроса);
    # нужно комментариям: в промпт уходит инструкция, а в историю — сам пост
    history_text: str | None = None
    history_name: str | None = None
    # не писать этот ход в историю (повторно уже сохранён пассивным контекстом)
    save_history: bool = True


@dataclass
class AgentReply:
    text: str
    tool_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Agent:
    def __init__(self, llm: LLMClient | None = None) -> None:
        self.llm = llm or get_llm()

    async def respond(self, req: AgentRequest, on_delta: OnDelta | None = None) -> AgentReply:
        """Ответ агента. on_delta — колбэк стриминга (накопленный текст целиком)."""
        settings = get_settings()
        query = req.text or ""
        local_mem, global_mem, used_ids = await gather_memories(
            chat_id=req.chat_id, query=query, user_id=req.user_id
        )
        if used_ids:
            await repo.bump_memory_hits(used_ids)

        use_tools = req.use_tools and req.mode != "comment"
        tool_schemas = openai_tools(registry.schemas()) if use_tools else []

        system_prompt = build_system_prompt(
            mode=req.mode,
            chat_title=req.chat_title,
            user_label=req.speaker or req.username,
            memories=local_mem,
            global_memories=global_mem,
            extra_persona=req.extra_persona,
            tool_names=registry.names() if use_tools else (),
        )

        messages: list[dict] = [{"role": "system", "content": system_prompt}]
        if req.use_history:
            budget = settings.comment_char_budget if req.mode == "comment" else settings.context_char_budget
            limit = settings.comment_history_messages if req.mode == "comment" else settings.history_max_messages
            messages.extend(await self._history(req, budget, limit))

        user_text = build_user_message(req.text, speaker=req.speaker if req.mode != "private" else None,
                                       reply_to=req.reply_to)
        messages.append({"role": "user", "content": user_text[: budget_user(req)]})

        await self._save_user_message(req, user_text)

        max_tokens = 220 if req.mode == "comment" else settings.llm_max_tokens
        temperature = 0.9 if req.mode == "comment" else settings.llm_temperature

        total_prompt = 0
        total_completion = 0
        calls = 0
        text = ""
        try:
            for _ in range(MAX_TOOL_ROUNDS if use_tools else 1):
                if on_delta is not None:
                    result = await self.llm.stream_chat(
                        messages,
                        on_delta=on_delta,
                        tools=tool_schemas or None,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    )
                else:
                    result = await self.llm.chat(
                        messages,
                        tools=tool_schemas or None,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    )
                calls += 1
                total_prompt += result.prompt_tokens
                total_completion += result.completion_tokens
                text = result.text

                if not result.tool_calls:
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": result.text or None,
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"},
                            }
                            for tc in result.tool_calls
                        ],
                    }
                )
                ctx = SkillContext(
                    chat_id=req.chat_id,
                    user_id=req.user_id,
                    chat_kind=req.chat_kind,
                    chat_title=req.chat_title,
                    username=req.username,
                    is_admin=req.is_admin,
                    message_text=req.text,
                )
                for tc in result.tool_calls:
                    args = _parse_args(tc.function.arguments)
                    output = await registry.call(tc.function.name, ctx, args)
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": output[:1500]})
        except LLMError as exc:
            log.error("LLM error: %s", exc)
            return AgentReply(text="", tool_calls=calls)

        text = (text or "").strip()
        if not text:
            text = FALLBACK_TEXT

        await repo.add_message(req.chat_id, "assistant", text, name="Нея")
        return AgentReply(
            text=text, tool_calls=calls, prompt_tokens=total_prompt, completion_tokens=total_completion
        )

    async def _history(self, req: AgentRequest, char_budget: int, limit: int | None = None) -> list[dict]:
        settings = get_settings()
        rows = await repo.recent_messages(req.chat_id, limit or settings.history_max_messages)
        out: list[dict] = []
        used = 0
        for row in reversed(rows):  # идём от свежих, чтобы бюджет уходил на актуальное
            text = " ".join((row.text or "").split())
            if not text:
                continue
            text = text[: MAX_USER_CHARS if row.role == "user" else MAX_ASSISTANT_CHARS]
            if used + len(text) > char_budget:
                break
            used += len(text)
            if row.role == "assistant":
                out.append({"role": "assistant", "content": text})
            else:
                prefix = f"{row.name}: " if row.name and req.mode != "private" else ""
                out.append({"role": "user", "content": prefix + text})
        out.reverse()
        # диалог должен начинаться с реплики пользователя (некоторые провайдеры капризны)
        while out and out[0]["role"] == "assistant":
            out.pop(0)
        return out

    async def _save_user_message(self, req: AgentRequest, text: str) -> None:
        if not req.save_history:
            return
        stored = (req.history_text or text).strip()
        if not stored:
            return
        name = req.history_name or (req.speaker if req.mode != "private" else None)
        await repo.add_message(req.chat_id, "user", stored, user_id=req.user_id, name=name)


def budget_user(req: AgentRequest) -> int:
    return 1500 if req.mode == "comment" else 3000


def _parse_args(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        value: Any = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}


_agent: Agent | None = None


def get_agent() -> Agent:
    global _agent
    if _agent is None:
        _agent = Agent()
    return _agent
