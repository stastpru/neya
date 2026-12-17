"""Общие помощники хендлеров: активность, лимиты, отправка ответов, рефлексия."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import Iterable

from aiogram import Bot
from aiogram.enums import ChatAction, ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message, ReplyParameters

from neya.agent import AgentRequest, get_agent
from neya.config import get_settings
from neya.db import repo
from neya.limits import check_user, consume, is_limited
from neya.memory import reflect
from neya.richtext import build_rich_message, looks_rich

log = logging.getLogger(__name__)

MAX_TG_LEN = 3900
_chat_locks: dict[int, asyncio.Lock] = {}
_reflect_counters: dict[int, int] = {}
_reflect_tasks: set[asyncio.Task] = set()


def chat_lock(chat_id: int) -> asyncio.Lock:
    lock = _chat_locks.get(chat_id)
    if lock is None:
        lock = asyncio.Lock()
        _chat_locks[chat_id] = lock
    return lock


def user_label(message: Message) -> str:
    user = message.from_user
    if user is None:
        return "кто-то"
    if user.username:
        return f"{user.first_name or user.username} (@{user.username})"
    return user.first_name or f"id{user.id}"


# aiogram 3.x: у Bot НЕТ свойства .username — только кэш getMe в bot._me.
# Поэтому юзернеймы запоминаем на старте (bot.py) и лениво достаём из кэша.
_bot_usernames: set[str] = set()
_bot_id: int | None = None


def _identity_names(me) -> list[str]:
    names = [getattr(me, "username", None)]
    names.extend(getattr(me, "active_usernames", None) or ())
    return [str(name).lower() for name in names if name]


def set_bot_identity(me) -> None:
    """Запомнить id и все @юзернеймы бота (main + active_usernames)."""
    global _bot_id
    if me is None:
        return
    _bot_id = getattr(me, "id", None)
    _bot_usernames.update(_identity_names(me))


def bot_usernames(bot: Bot | None = None) -> set[str]:
    """Все @юзернеймы бота в нижнем регистре; пусто, если getMe ещё не было."""
    names = set(_bot_usernames)
    me = getattr(bot, "_me", None) if bot is not None else None
    if me is not None:
        names.update(_identity_names(me))
    return names


def bot_user_id(bot: Bot | None = None) -> int | None:
    me = getattr(bot, "_me", None) if bot is not None else None
    if me is not None:
        return getattr(me, "id", None)
    return _bot_id


def bot_username(message: Message) -> str | None:
    """Один юзернейм бота (для обратной совместимости) или None."""
    names = bot_usernames(getattr(message, "bot", None))
    return sorted(names)[0] if names else None


def is_admin(user_id: int | None) -> bool:
    return bool(user_id) and user_id in get_settings().admin_ids


async def register_activity(message: Message) -> None:
    """Пишем юзера/чат/участника в базу. Не критично для ответа — ошибки глотаем."""
    user = message.from_user
    chat = message.chat
    try:
        kind = chat.type
        await repo.touch_chat(chat.id, chat.title or chat.full_name, str(kind))
        await repo.bump_chat_messages(chat.id)
        if user is not None and not user.is_bot:
            await repo.touch_user(user.id, user.username, user.first_name)
            await repo.touch_member(chat.id, user.id, user.first_name)
    except Exception:  # noqa: BLE001
        log.exception("register_activity failed for chat %s", chat.id)


async def save_context_message(message: Message, text: str) -> None:
    """Пассивный контекст: обычная реплика в чате попадает в историю.

    Без этого Нея «слышала» только обращения к себе, и случайная реплика
    или комментарий рождались без знания, о чём вообще разговор.
    """
    settings = get_settings()
    if not settings.passive_context:
        return
    text = " ".join((text or "").split())
    if not text:
        return
    user = message.from_user
    try:
        await repo.add_message(
            message.chat.id,
            "user",
            text[: settings.passive_context_chars],
            user_id=user.id if user is not None else None,
            name=user_label(message) if user is not None else None,
        )
    except Exception:  # noqa: BLE001 — контекст не критичен для ответа
        log.exception("save_context_message failed for chat %s", message.chat.id)


async def _send_rich(message: Message, text: str) -> Message | None:
    """Отправить rich-сообщение (markdown). None — если Telegram такой не принял."""
    rich = build_rich_message(text)
    if rich is None:
        return None
    try:
        return await message.bot.send_rich_message(
            chat_id=message.chat.id,
            rich_message=rich,
            reply_parameters=ReplyParameters(message_id=message.message_id),
        )
    except TelegramBadRequest as exc:
        log.info("rich-сообщение отклонено (%s) — откат на HTML", exc)
        return None
    except Exception:  # noqa: BLE001 — rich не должен ломать ответ
        log.debug("rich-отправка не удалась", exc_info=True)
        return None


async def send_long(message: Message, text: str, *, rich: bool | None = None) -> Message | None:
    """Ответ с разбивкой на части; при возможности — одним rich-сообщением."""
    text = (text or "").strip()
    if not text:
        return None
    settings = get_settings()
    rich_enabled = settings.rich_messages if rich is None else rich
    if rich_enabled and looks_rich(text, settings.rich_min_chars):
        sent = await _send_rich(message, text)
        if sent is not None:
            return sent

    chunks = _split(text, MAX_TG_LEN)
    last: Message | None = None
    for index, chunk in enumerate(chunks):
        payload = md_to_html(chunk)
        try:
            if index == 0:
                last = await message.reply(payload, parse_mode="HTML")
            else:
                last = await message.answer(payload, parse_mode="HTML")
        except TelegramBadRequest:
            # разметка не распарсилась — отправляем как есть
            if index == 0:
                last = await message.reply(chunk, parse_mode=None)
            else:
                last = await message.answer(chunk, parse_mode=None)
        except Exception:  # noqa: BLE001 — fallback без реплая
            last = await message.answer(chunk, parse_mode=None)
    return last


class DraftStreamer:
    """Живой черновик ответа в личке через bot.send_message_draft().

    Черновик не является сообщением: он исчезает, когда бот присылает финальный
    ответ. Поэтому стрим — это только «печатает вслух», история не засоряется.
    """

    def __init__(
        self,
        bot: Bot,
        chat_id: int,
        *,
        interval: float = 1.0,
        limit: int = MAX_TG_LEN,
    ) -> None:
        import random

        self._bot = bot
        self._chat_id = chat_id
        self._draft_id = random.randint(1, 2**31 - 1)
        self._interval = max(0.4, float(interval))
        self._limit = limit
        self._last_at = 0.0
        self._last_text = ""
        self.failed = False

    async def push(self, text: str) -> None:
        """Обновить черновик (вызывается агентом на каждом куске текста)."""
        if self.failed:
            return
        text = (text or "").strip()[: self._limit]
        if not text or text == self._last_text:
            return
        loop = asyncio.get_running_loop()
        now = loop.time()
        if now - self._last_at < self._interval:
            return
        self._last_at = now
        self._last_text = text
        try:
            await self._bot.send_message_draft(
                chat_id=self._chat_id,
                draft_id=self._draft_id,
                text=text,
            )
        except Exception:  # noqa: BLE001 — стриминг не критичен
            self.failed = True
            log.info("черновики недоступны — отвечу обычным сообщением", exc_info=True)


def md_to_html(text: str) -> str:
    """**жирный**, *курсив*, `код`, ```блок``` → HTML-теги Telegram."""
    escaped = html.escape(text, quote=False)
    escaped = re.sub(r"^#{1,6}\s*", "", escaped, flags=re.MULTILINE)
    escaped = re.sub(r"```(?:[a-zA-Z]+)?\n?(.+?)```", r"<pre>\1</pre>", escaped, flags=re.DOTALL)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped, flags=re.DOTALL)
    escaped = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", escaped)
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    return escaped


def _split(text: str, size: int) -> list[str]:
    if len(text) <= size:
        return [text]
    chunks, current = [], ""
    for paragraph in text.split("\n"):
        candidate = f"{current}\n{paragraph}" if current else paragraph
        if len(candidate) <= size:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(paragraph) > size:
            chunks.append(paragraph[:size])
            paragraph = paragraph[size:]
        current = paragraph
    if current:
        chunks.append(current)
    return chunks


async def maybe_reflect(chat_id: int, chat_title: str | None = None) -> None:
    """Раз в N сообщений — фоновое сжатие истории в память (дешёвая модель)."""
    settings = get_settings()
    counter = _reflect_counters.get(chat_id, 0) + 1
    if counter < settings.reflect_every:
        _reflect_counters[chat_id] = counter
        return
    _reflect_counters[chat_id] = 0
    task = asyncio.create_task(reflect(chat_id, get_agent().llm, chat_title=chat_title))
    _reflect_tasks.add(task)
    task.add_done_callback(_reflect_tasks.discard)


async def answer_with_agent(
    message: Message,
    *,
    mode: str = "private",
    scope: str = "private",
    text: str | None = None,
    use_history: bool = True,
    use_tools: bool = True,
    typing: bool = True,
    stream: bool = False,
    rich: bool | None = None,
    history_text: str | None = None,
    history_name: str | None = None,
    save_history: bool = True,
) -> str | None:
    """Единая точка: лимиты → агент → ответ. Возвращает текст ответа или None."""
    bot: Bot = message.bot
    base_user = message.from_user or (await bot.me())
    user_id = base_user.id
    if message.from_user is None and message.sender_chat is not None:
        user_id = message.sender_chat.id  # пост канала: считаем статистику по каналу
    chat_id = message.chat.id
    settings = get_settings()

    user_row = await repo.get_user(user_id)
    if user_row is not None and user_row.is_banned:
        log.info("забаненный %s пытался писать в %s", user_id, chat_id)
        return None

    if is_limited(scope) and not is_admin(user_id):
        state = await check_user(user_id)
        if not state.allowed:
            if "access denied" in state.reason:
                return None
            await message.reply(
                f"На сегодня лимит исчерпан ({state.used}/{state.limit}). Приходи завтра — я никуда не денусь."
            )
            return None

    text = (text if text is not None else (message.text or message.caption or "")).strip()
    if not text:
        return None

    await repo.bump_usage(user_id, scope)

    reply_to = None
    if message.reply_to_message and message.reply_to_message.from_user:
        reply_to = message.reply_to_message.from_user.first_name

    request = AgentRequest(
        chat_id=chat_id,
        text=text,
        user_id=user_id,
        chat_kind=str(message.chat.type),
        chat_title=message.chat.title or message.chat.full_name,
        username=base_user.username,
        speaker=user_label(message) if mode != "private" else None,
        reply_to=reply_to,
        mode=mode,
        is_admin=user_id in settings.admin_ids,
        extra_persona=await _chat_persona(chat_id),
        use_history=use_history,
        use_tools=use_tools,
        history_text=history_text,
        history_name=history_name,
        save_history=save_history,
    )

    async with chat_lock(chat_id):
        streamer: DraftStreamer | None = None
        if stream and settings.streaming and message.chat.type == ChatType.PRIVATE:
            streamer = DraftStreamer(bot, chat_id, interval=settings.stream_interval)
        try:
            if typing and streamer is None:
                await bot.send_chat_action(chat_id, ChatAction.TYPING)
            reply = await get_agent().respond(request, on_delta=streamer.push if streamer else None)
        except Exception:  # noqa: BLE001 — бот не должен падать из-за одного сообщения
            log.exception("agent failed in chat %s", chat_id)
            await message.reply("Что-то сломалось на моей стороне. Попробуй ещё раз через минуту.")
            return None

    if not reply.text:
        return None
    await send_long(message, reply.text, rich=rich)
    await maybe_reflect(chat_id, message.chat.title)
    return reply.text


async def _chat_persona(chat_id: int) -> str | None:
    try:
        chat = await repo.get_chat(chat_id)
        return chat.persona if chat else None
    except Exception:  # noqa: BLE001
        return None


def extract_text(message: Message) -> str:
    """Текст сообщения с учётом подписи к медиа."""
    return (message.text or message.caption or "").strip()


def mention_tokens() -> Iterable[str]:
    return ("нея", "ней", "нее", "нею", "neya")
