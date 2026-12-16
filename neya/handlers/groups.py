"""Группы и супергруппы: обращение по имени, реплай, редкие случайные реплики."""

from __future__ import annotations

import logging
import random
import re

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from neya.config import get_settings
from neya.db import repo
from neya.handlers.common import (
    answer_with_agent,
    bot_user_id,
    bot_usernames,
    extract_text,
    is_admin,
    register_activity,
)
from neya.limits import check_user
from neya.memory import forget_chat, remember

log = logging.getLogger(__name__)
router = Router(name="groups")

# Обращение по имени. «ней»/«нее» намеренно нет: это обычные местоимения,
# и Нея влезала бы в половину разговоров.
NAME_PATTERN = re.compile(r"\b(?:нея|нею|неей|ne[yi]a|neia)\b", re.IGNORECASE)
MIN_RANDOM_LEN = 12


def bot_ids(message: Message) -> tuple[int | None, set[str]]:
    return bot_user_id(message.bot), bot_usernames(message.bot)


def is_addressed(message: Message) -> bool:
    """Обращение: @юзернейм (любой), реплай на Нею или её имя в тексте."""
    me_id, names = bot_ids(message)
    lowered = extract_text(message).lower()

    if any(f"@{name}" in lowered for name in names):
        return True

    replied = message.reply_to_message.from_user if message.reply_to_message else None
    if replied is not None and replied.is_bot:
        if me_id is not None and replied.id == me_id:
            return True
        if replied.username and replied.username.lower() in names:
            return True

    return bool(NAME_PATTERN.search(lowered))


async def reply_chance(chat_id: int) -> float:
    chat = await repo.get_chat(chat_id)
    if chat is not None and chat.random_reply_chance is not None:
        return float(chat.random_reply_chance)
    return get_settings().default_random_reply_chance


def _should_skip(message: Message) -> bool:
    if message.from_user is None or message.from_user.is_bot:
        return True
    if message.is_automatic_forward or message.sender_chat is not None:
        return True  # посты каналов — отдельный роутер
    if getattr(message, "is_topic_message", False) and getattr(message, "forum_topic_created", None):
        return True
    return False


@router.message(F.chat.type.in_({"group", "supergroup"}), Command("limit"))
async def group_limit(message: Message) -> None:
    state = await check_user(message.from_user.id)
    if state.reason.startswith("access denied"):
        return
    await message.reply(f"У тебя сегодня {state.remaining} из {state.limit} запросов.")


@router.message(F.chat.type.in_({"group", "supergroup"}), Command("memory"))
async def group_memory(message: Message) -> None:
    rows = await repo.list_memories("chat", message.chat.id, limit=10)
    if not rows:
        await message.reply("Про этот чат пока ничего не запомнила.")
        return
    await message.reply("Помню про этот чат:\n" + "\n".join(f"• {r.content}" for r in rows)[:3500])


@router.message(F.chat.type.in_({"group", "supergroup"}), Command("remember"))
async def group_remember(message: Message, command: CommandObject) -> None:
    payload = (command.args or "").strip()
    if not payload:
        await message.reply("Напиши: /remember что запомнить")
        return
    ok = await remember(payload, scope="chat", chat_id=message.chat.id, user_id=message.from_user.id,
                        kind="fact", importance=4)
    await message.reply("Запомнила." if ok else "Это уже есть в памяти.")


@router.message(F.chat.type.in_({"group", "supergroup"}), Command("forget"))
async def group_forget(message: Message) -> None:
    if not is_admin(message.from_user.id) and not await _is_chat_admin(message):
        await message.reply("Стереть память чата может только админ.")
        return
    removed = await forget_chat(message.chat.id)
    await message.reply(f"Стерла историю и {removed} записей памяти.")


async def _is_chat_admin(message: Message) -> bool:
    try:
        member = await message.bot.get_chat_member(message.chat.id, message.from_user.id)
        return member.status in ("administrator", "creator")
    except Exception:  # noqa: BLE001
        return False


@router.message(F.chat.type.in_({"group", "supergroup"}))
async def group_message(message: Message) -> None:
    if _should_skip(message):
        return
    text = extract_text(message)
    if not text:
        return

    await register_activity(message)
    if text.startswith("/"):
        return  # неизвестные команды игнорируем, чтобы не спамить

    addressed = is_addressed(message)
    if not addressed:
        if len(text) < MIN_RANDOM_LEN:
            return
        chance = await reply_chance(message.chat.id)
        if chance <= 0 or random.random() > chance:
            return
        await answer_with_agent(
            message,
            mode="group",
            scope="random",  # без лимита
            text=text,
            use_history=True,
            use_tools=False,  # случайные реплики — максимально дёшево
        )
        return

    # убираем @упоминания из текста, чтобы не мешали модели
    _, names = bot_ids(message)
    for name in names:
        text = re.sub(rf"@{name}", "", text, flags=re.IGNORECASE)
    text = text.strip()
    await answer_with_agent(message, mode="group", scope="group", text=text or "привет")
