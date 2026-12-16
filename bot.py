"""Нея — модульный ИИ-агент для Telegram.

Запуск:  . venv/bin/activate && set -a && source .env && set +a && python bot.py
"""

from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.types import BotCommand

from neya.admin import start_admin_server
from neya.config import Settings, get_settings
from neya.db import init_db, dispose_db
from neya.handlers import setup_routers
from neya.handlers.common import set_bot_identity
from neya.llm import close_llm
from neya.skills import init_skills, shutdown_skills

log = logging.getLogger("neya")

COMMANDS = [
    BotCommand(command="start", description="начать разговор"),
    BotCommand(command="help", description="что я умею"),
    BotCommand(command="memory", description="что я помню"),
    BotCommand(command="remember", description="запомнить факт"),
    BotCommand(command="forget", description="стереть историю чата"),
    BotCommand(command="limit", description="остаток запросов на сегодня"),
    BotCommand(command="skills", description="мои инструменты"),
]


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)


def build_session(settings: Settings) -> AiohttpSession | None:
    """None — официальный api.telegram.org, иначе сессия через свой Bot API.

    Прокси (например Cloudflare Worker) должен поддерживать схему
    <base>/bot<token>/<method> — её и строит TelegramAPIServer.from_base.
    """
    base = settings.telegram_base_url
    if not base:
        return None
    if not base.startswith(("http://", "https://")):
        log.warning("TELEGRAM_API_BASE=%r без http(s) — игнорирую, работаю через api.telegram.org", base)
        return None
    log.info("Bot API через прокси: %s", base)
    return AiohttpSession(api=TelegramAPIServer.from_base(base))


async def main() -> None:
    setup_logging()
    settings = get_settings()

    if not settings.bot_token or ":" not in settings.bot_token:
        sys.exit("BOT_TOKEN не задан. Скопируй .env.example в .env и вставь токен от @BotFather.")
    if not settings.llm_api_key:
        log.warning("LLM_API_KEY пуст — запросы к модели будут падать. Проверь .env")

    await init_db()
    await init_skills()
    log.info("скиллы: %s", ", ".join(_skill_names()))

    # parse_mode=None: статические тексты (/help и др.) не должны ломаться на символах
    # вроде "<факт>". HTML включаем точечно при отправке ответов модели.
    bot = Bot(
        token=settings.bot_token,
        session=build_session(settings),
        default=DefaultBotProperties(parse_mode=None),
    )
    dp = Dispatcher()
    setup_routers(dp)

    admin_runner = None
    try:
        if settings.admin_password and settings.admin_password != "change-me":
            admin_runner = await start_admin_server()
        else:
            log.warning("ADMIN_PASSWORD не изменён — веб-админка не запущена")

        try:
            await asyncio.wait_for(bot.set_my_commands(COMMANDS), timeout=15)
        except Exception as exc:  # noqa: BLE001
            log.warning("не удалось обновить команды (сеть?): %s", exc)

        try:
            me = await asyncio.wait_for(bot.me(), timeout=15)
            set_bot_identity(me)  # aiogram 3.x: Bot.username не существует, кэшируем сами
            log.info("Нея на связи: @%s (id %s)", me.username, me.id)
        except Exception as exc:  # noqa: BLE001 — сеть может быть недоступна, поллинг сам переподключится
            log.warning("связи с Telegram API нет (%s). Проверь сеть — поллинг продолжит попытки.", exc)

        log.info("поллинг запущен")

        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        if admin_runner is not None:
            await admin_runner.cleanup()
        await shutdown_skills()
        await close_llm()
        await bot.session.close()
        await dispose_db()
        log.info("Нея выключилась")

def _skill_names() -> list[str]:
    from neya.skills import registry

    return registry.names()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
