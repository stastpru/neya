"""Скилл связи с администрацией: сообщение от собеседника уходит каждому админу из .env."""

from __future__ import annotations

import logging
import time

from neya.config import get_settings
from neya.skills.base import SkillContext, skill

log = logging.getLogger(__name__)

# последний раз, когда пользователю удалось передать сообщение (user_id → monotonic)
_last_sent: dict[int, float] = {}
MAX_TEXT = 1500


def _who(ctx: SkillContext) -> str:
    parts = []
    if ctx.username:
        parts.append(f"@{ctx.username}")
    if ctx.user_id:
        parts.append(f"id {ctx.user_id}")
    if ctx.chat_kind != "private" and ctx.chat_id:
        place = f"чат «{ctx.chat_title}»" if ctx.chat_title else f"чат {ctx.chat_id}"
        parts.append(place)
    return ", ".join(parts) or "неизвестный собеседник"


@skill(
    "contact_admin",
    "Передать сообщение или просьбу живому администратору (владельцу бота) в личку. "
    "Используй, когда человек просит связаться с админом, жалуется, сообщает о проблеме, "
    "просит разбан/лимит или что-то важное, что должна увидеть живая команда. "
    "Параметр text — суть сообщения своими словами, вместе с контекстом.",
    {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "Что именно передать админу: суть просьбы/жалобы и важные детали.",
            }
        },
        "required": ["text"],
    },
)
async def contact_admin(ctx: SkillContext, text: str) -> str:
    settings = get_settings()
    admins = [a for a in settings.admin_ids if a]
    if not admins:
        return "Ошибка: в .env не задан ни один админ (ADMIN_IDS), передать некому."

    body = (text or "").strip()
    if not body:
        return "Ошибка: пустое сообщение — нечего передавать."
    body = body[:MAX_TEXT]

    if ctx.user_id and ctx.user_id in admins:
        return "Это же админ — пиши себе в личку, я тут не посредник."

    if ctx.bot is None:
        log.error("contact_admin без бота в контексте")
        return "Ошибка: нет доступа к Telegram, передать не смогла."

    now = time.monotonic()
    cooldown = max(0, int(settings.contact_admin_cooldown))
    if cooldown and ctx.user_id:
        last = _last_sent.get(ctx.user_id, 0.0)
        if now - last < cooldown:
            left = int(cooldown - (now - last))
            return f"Слишком часто: сообщение уже передано, следующее можно через {left} с."
        _last_sent[ctx.user_id] = now

    note = f"📬 Сообщение через Нею\nОт: {_who(ctx)}\n\n{body}"
    delivered = 0
    failed = 0
    for admin_id in admins:
        try:
            await ctx.bot.send_message(admin_id, note)
            delivered += 1
        except Exception:  # noqa: BLE001 — один недоступный админ не должен ломать остальных
            failed += 1
            log.warning("не удалось передать сообщение админу %s", admin_id, exc_info=True)

    if delivered == 0:
        return "Ошибка: не удалось доставить ни одному админу (возможно, они не начинали диалог с ботом)."
    if failed:
        return f"Передала админам ({delivered} из {delivered + failed}). Расскажи человеку, что сообщение ушло."
    return "Передала всем админам. Скажи человеку, что его сообщение ушло и ему ответят."
