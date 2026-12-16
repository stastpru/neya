"""Админ-команды в самом Telegram: баны и лимиты без открытия веб-панели."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from neya.config import get_settings
from neya.db import repo
from neya.handlers.common import is_admin

log = logging.getLogger(__name__)
router = Router(name="admin")
router.message.filter(F.chat.type == ChatType.PRIVATE)


def _target(args: str | None) -> tuple[int | None, str]:
    parts = (args or "").split(maxsplit=1)
    if not parts:
        return None, ""
    raw = parts[0].lstrip("@")
    try:
        return int(raw), parts[1] if len(parts) > 1 else ""
    except ValueError:
        return None, parts[1] if len(parts) > 1 else ""


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return
    s = get_settings()
    await message.answer(
        "Админка: http://%s:%s/\n\n"
        "Команды:\n"
        "/ban <id> [причина]\n"
        "/unban <id>\n"
        "/setlimit <id> <N|0=безлимит>\n"
        "/stats — сводка\n"
        "/sayall <chat_id> <текст> — написать в чат от имени Неи" % (s.admin_host, s.admin_port)
    )


@router.message(Command("ban"))
async def cmd_ban(message: Message, command: CommandObject) -> None:
    if not is_admin(message.from_user.id):
        return
    user_id, reason = _target(command.args)
    if user_id is None:
        await message.answer("Формат: /ban 123456789 спам")
        return
    if user_id in get_settings().admin_ids:
        await message.answer("Админа банить нельзя.")
        return
    await repo.touch_user(user_id)
    await repo.set_ban(user_id, True, reason or "решение администратора")
    await message.answer(f"Юзер {user_id} забанен. Причина: {reason or 'не указана'}")


@router.message(Command("unban"))
async def cmd_unban(message: Message, command: CommandObject) -> None:
    if not is_admin(message.from_user.id):
        return
    user_id, _ = _target(command.args)
    if user_id is None:
        await message.answer("Формат: /unban 123456789")
        return
    await repo.set_ban(user_id, False)
    await message.answer(f"Юзер {user_id} разбанен.")


@router.message(Command("setlimit"))
async def cmd_setlimit(message: Message, command: CommandObject) -> None:
    if not is_admin(message.from_user.id):
        return
    parts = (command.args or "").split()
    if len(parts) < 2:
        await message.answer("Формат: /setlimit 123456789 50 (0 или -1 — безлимит)")
        return
    try:
        user_id, limit = int(parts[0]), int(parts[1])
    except ValueError:
        await message.answer("ID и лимит должны быть числами.")
        return
    await repo.set_daily_limit(user_id, None if limit in (0, -1) else limit)
    await message.answer(
        f"Лимит для {user_id}: {'безлимит' if limit in (0, -1) else limit} запросов в сутки."
    )


@router.message(Command("sayall"))
async def cmd_sayall(message: Message, command: CommandObject) -> None:
    if not is_admin(message.from_user.id):
        return
    parts = (command.args or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Формат: /sayall -100123456789 текст")
        return
    try:
        chat_id = int(parts[0])
    except ValueError:
        await message.answer("chat_id должен быть числом.")
        return
    try:
        await message.bot.send_message(chat_id, parts[1])
    except Exception as exc:  # noqa: BLE001
        await message.answer(f"Не отправилось: {exc}")
        return
    await message.answer("Отправила.")
