"""Память Неи: локальная (чат) + глобальная (люди/все чаты) + сжатие истории.

Экономия токенов:
* в промпт попадает максимум N коротких фактов, отобранных по ключевым словам;
* история сжимается дешёвой моделью раз в REFLECT_EVERY сообщений в 2–4 факта;
* общая память ограничена по объёму (prune), мусор вытесняется.
"""

from __future__ import annotations

import logging
import re

from neya.db import repo
from neya.config import get_settings
from neya.llm import LLMClient, cheap_messages
from neya.prompt import build_user_message

log = logging.getLogger(__name__)

MAX_LOCAL_CHARS = 700
MAX_GLOBAL_CHARS = 400


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text[:limit]


async def gather_memories(
    *, chat_id: int, query: str, user_id: int | None = None
) -> tuple[list[str], list[str], list[int]]:
    settings = get_settings()
    used_ids: list[int] = []

    local_rows = await repo.search_memories(query, "chat", chat_id, limit=settings.memory_top_k)
    local: list[str] = []
    budget = MAX_LOCAL_CHARS
    for row in local_rows:
        line = _clip(row.content, 200)
        if len(line) > budget:
            break
        budget -= len(line)
        local.append(line)
        used_ids.append(row.id)

    glob: list[str] = []
    if settings.global_memory_enabled:
        rows = await repo.search_memories(query, "global", None, limit=settings.memory_top_k)
        budget = MAX_GLOBAL_CHARS
        for row in rows:
            line = _clip(row.content, 160)
            if len(line) > budget:
                break
            # не тащим чужие личные данные без повода: только при совпадении по ключам
            if user_id and row.user_id and row.user_id != user_id and row.kind in ("preference", "fact"):
                if not _mentions(query, line):
                    continue
            budget -= len(line)
            glob.append(line)
            used_ids.append(row.id)

    return local, glob, used_ids


def _mentions(query: str, line: str) -> bool:
    tokens = {t.lower() for t in re.findall(r"\w{4,}", query or "")}
    hay = line.lower()
    return any(t in hay for t in tokens)


async def remember(
    content: str,
    *,
    scope: str = "chat",
    chat_id: int | None = None,
    user_id: int | None = None,
    kind: str = "fact",
    importance: int = 3,
) -> bool:
    if scope == "chat" and chat_id is None:
        scope = "global"
    memory_id = await repo.add_memory(
        content, scope=scope, chat_id=chat_id, user_id=user_id, kind=kind, importance=importance
    )
    if memory_id:
        await repo.prune_memories(scope, keep=600 if scope == "chat" else 300)
        return True
    return False


async def reflect(chat_id: int, llm: LLMClient, *, chat_title: str | None = None) -> None:
    """Сжимаем свежую историю в факты. Вызывается фоново, не блокирует ответ."""
    settings = get_settings()
    history = await repo.recent_messages(chat_id, settings.reflect_every)
    if len(history) < 6:
        return

    transcript = "\n".join(
        f"{m.name or ('Нея' if m.role == 'assistant' else 'user')}: {_clip(m.text, 240)}" for m in history
    )
    prompt = (
        "Ниже переписка из Telegram-чата. Выдели то, что стоит запомнить надолго.\n"
        "Верни до 4 строк в формате: КАТЕГОРИЯ | текст факта (до 140 символов).\n"
        "КАТЕГОРИЯ: около = про чат/компанию/атмосферу; человек = устойчивый факт о конкретном участнике "
        "(привычки, интересы, проекты); случай = разовое и бесполезное (не включай).\n"
        "Не выдумывай. Если запоминать нечего — верни слово ПУСТО.\n\n"
        f"Чат: {chat_title or chat_id}\n{transcript}"
    )
    try:
        answer = await llm.complete(
            cheap_messages("Ты аккуратный архивариус. Пишешь только факты из текста.", prompt), max_tokens=220
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("reflect: LLM error: %s", exc)
        return

    if not answer or "ПУСТО" in answer.upper():
        return

    for raw in answer.splitlines():
        line = raw.strip(" -•\t")
        if not line or "|" not in line:
            continue
        category, _, fact = line.partition("|")
        fact = _clip(fact, 180)
        if len(fact) < 4:
            continue
        category = category.strip().lower()
        if category.startswith("человек"):
            await remember(fact, scope="global", kind="fact", importance=3, user_id=None)
        else:
            await remember(fact, scope="chat", chat_id=chat_id, kind="summary", importance=3)

    # история после сжатия может быть короче — оригиналы не удаляем, они сами вытесняются
    log.info("reflect: память чата %s обновлена", chat_id)


async def forget_chat(chat_id: int) -> int:
    rows = await repo.list_memories("chat", chat_id, limit=1000)
    removed = 0
    for row in rows:
        if await repo.delete_memory(row.id):
            removed += 1
    await repo.clear_history(chat_id)
    return removed


async def profile_hint(user_id: int, chat_id: int, query: str) -> list[str]:
    """Короткая справка о собеседнике — один-два факта, не больше."""
    rows = await repo.search_memories(query or "человек", "global", None, limit=3)
    out = []
    for row in rows:
        if row.user_id == user_id:
            out.append(_clip(row.content, 120))
    return out[:2]


__all__ = ["gather_memories", "remember", "reflect", "forget_chat", "profile_hint", "build_user_message"]
