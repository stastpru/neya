"""Проверка сетевых скиллов: web_fetch и github_api (реальная сеть)."""

from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DB_URL", "sqlite+aiosqlite:////tmp/neya_net.db")
os.environ.setdefault("BOT_TOKEN", "1:T")
os.environ.setdefault("LLM_API_KEY", "x")

from neya.skills import init_skills, registry, shutdown_skills  # noqa: E402
from neya.skills.base import SkillContext  # noqa: E402


async def call(name: str, **args) -> None:
    print(f"\n=== {name} {args} ===")
    print(await registry.call(name, SkillContext(chat_id=1, user_id=1), args))


async def main() -> None:
    await init_skills()
    print("скиллы:", registry.names())

    # 1) защита от внутренних адресов
    await call("web_fetch", url="http://127.0.0.1:8000/admin")
    await call("web_fetch", url="http://localhost:8000/")
    await call("web_fetch", url="http://192.168.1.1/")
    await call("web_fetch", url="ftp://example.com/file")
    await call("web_fetch", url="http://169.254.169.254/latest/meta-data/")

    # 2) живая сеть
    await call("web_fetch", url="https://example.com")
    await call("web_fetch", url="https://api.github.com/zen")

    # 3) github
    await call("github_api", path="repos/aiogram/aiogram")
    await call("github_api", path="search/repositories?q=aiogram&sort=stars")
    await call("github_api", path="repos/aiogram/aiogram/releases?per_page=2")
    await call("github_api", path="repos/nonexistent-owner-xyz/nope")

    await shutdown_skills()


asyncio.run(main())
