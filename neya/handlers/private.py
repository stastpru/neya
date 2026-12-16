"""Личка: приветствие, команды памяти, обычный разговор."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from neya.config import get_settings
from neya.db import repo
from neya.handlers.common import answer_with_agent, extract_text, is_admin, register_activity
from neya.limits import check_user
from neya.memory import forget_chat

log = logging.getLogger(__name__)
router = Router(name="private")
router.message.filter(F.chat.type == ChatType.PRIVATE)

GREETING = (
    "Привет, я Нея. Живая собеседница, а не справочная: помню, о чём мы говорили, "
    "и умею болтать без анкеты.\n\n"
    "Можешь просто написать что угодно. Команды: /help, /memory, /reset, /limit."
)
HELP = (
    "Что я умею:\n"
    "• болтать и помнить контекст — просто пиши\n"
    "• /memory — что я о тебе помню\n"
    "• /remember <факт> — запомнить навсегда\n"
    "• /forget — стереть историю и память этого чата\n"
    "• /limit — остаток запросов на сегодня\n"
    "• /skills — мои инструменты\n\n"
    "В группах я отвечаю, когда ко мне обращаются по имени или реплаем, "
    "иногда вставляюсь в разговор сама, и комментирую посты в каналах."
)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await register_activity(message)
    await message.answer(GREETING)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await register_activity(message)
    await message.answer(HELP)


@router.message(Command("limit"))
async def cmd_limit(message: Message) -> None:
    user = message.from_user
    state = await check_user(user.id)
    if state.reason.startswith("access denied"):
        await message.answer("Доступа к боту нет.")
        return
    await message.answer(
        f"Сегодня использовано {state.used} из {state.limit}. Осталось: {state.remaining}."
    )


@router.message(Command("memory"))
async def cmd_memory(message: Message) -> None:
    chat_rows = await repo.list_memories("chat", message.chat.id, limit=12)
    global_rows = await repo.list_memories("global", None, limit=6)
    if not chat_rows and not global_rows:
        await message.answer("Пока ничего важного не запомнила. Всё впереди.")
        return
    parts = ["Вот что у меня в памяти:"]
    if chat_rows:
        parts.append("\nЭтот чат:\n" + "\n".join(f"• {row.content}" for row in chat_rows))
    if global_rows:
        parts.append("\nО людях:\n" + "\n".join(f"• {row.content}" for row in global_rows))
    await message.answer("\n".join(parts)[:3900])


@router.message(Command("remember"))
async def cmd_remember(message: Message, command: CommandObject) -> None:
    payload = (command.args or "").strip()
    if not payload:
        await message.answer("Напиши так: /remember любит овсянку и ненавидит понедельники")
        return
    from neya.memory import remember

    ok = await remember(
        payload,
        scope="global",
        user_id=message.from_user.id,
        kind="fact",
        importance=4,
    )
    await message.answer("Запомнила." if ok else "Такое у меня уже записано.")


@router.message(Command("forget"))
async def cmd_forget(message: Message) -> None:
    removed = await forget_chat(message.chat.id)
    await message.answer(f"Стерла историю и {removed} записей памяти этого чата. Начинаем с чистого листа.")


@router.message(Command("skills"))
async def cmd_skills(message: Message) -> None:
    from neya.skills import registry

    skills = registry.all()
    lines = [f"• {s.name} — {s.description[:80]}" for s in skills[:40]]
    await message.answer("Мои инструменты:\n" + "\n".join(lines))


@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return
    data = await repo.stats()
    settings = get_settings()
    await message.answer(
        "Статистика:\n"
        f"• юзеров: {data['users_total']} (в бане {data['users_banned']})\n"
        f"• чатов: {data['chats_total']} (групп {data['groups']})\n"
        f"• сообщений в истории: {data['messages']}\n"
        f"• память: {data['memory_local']} локальных / {data['memory_global']} глобальных\n"
        f"• запросов сегодня: {data['requests_today']}\n\n"
        f"Админка: http://{settings.admin_host}:{settings.admin_port}/"
    )


@router.message(F.text.startswith("/"))
async def cmd_unknown(message: Message) -> None:
    await message.answer("Не знаю такую команду. /help — список того, что умею.")


@router.message(F.text | F.caption)
async def chat(message: Message) -> None:
    await register_activity(message)
    # stream=True — живой черновик ответа (send_message_draft), rich=True — rich-сообщения
    await answer_with_agent(
        message,
        mode="private",
        scope="private",
        text=extract_text(message),
        stream=True,
        rich=True,
    )


@router.message()
async def non_text(message: Message) -> None:
    await register_activity(message)
    await message.answer("Я пока понимаю только текст (и подписи к картинкам).")
