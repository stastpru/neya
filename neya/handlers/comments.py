"""Комментарии к постам в группе обсуждения (и к постам канала)."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import Message

from neya.db import repo
from neya.handlers.common import answer_with_agent
from neya.prompt import build_user_message

log = logging.getLogger(__name__)
router = Router(name="comments")


def is_channel_post(message: Message) -> bool:
    """Автопересланный пост канала в привязанной группе обсуждения."""
    return bool(message.is_automatic_forward) or (
        message.sender_chat is not None and message.sender_chat.type == "channel"
    )


async def _auto_comment_enabled(chat_id: int) -> bool:
    chat = await repo.get_chat(chat_id)
    return True if chat is None else bool(chat.auto_comment_posts)


def _post_text(message: Message) -> str:
    return (message.text or message.caption or "").strip()


@router.message(F.chat.type.in_({"group", "supergroup"}), is_channel_post)
async def comment_on_post(message: Message) -> None:
    text = _post_text(message)
    if not text:
        return
    if not await _auto_comment_enabled(message.chat.id):
        return

    channel = message.sender_chat.title if message.sender_chat else "канал"
    body = text[:2500]
    prompt = (
        f"Пост из канала «{channel}»:\n---\n{body}\n---\n"
        "Напиши короткий живой комментарий к этому посту (1–2 предложения)."
    )
    await answer_with_agent(
        message,
        mode="comment",
        scope="post",  # без лимита
        text=prompt,
        use_history=True,  # видеть прошлые посты и свои комментарии в этом чате
        use_tools=False,
        typing=False,
        history_text=f"Пост из канала «{channel}»: {text[:600]}",
        history_name="пост",
    )


@router.channel_post()
async def comment_on_channel_post(message: Message) -> None:
    """Если бот админ в самом канале — комментировать негде, но можно поставить реакцию-реплику."""
    return
