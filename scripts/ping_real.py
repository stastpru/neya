"""Разовый пинг реального сервера ThreadCraft (проверка скилла вживую)."""

from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DB_URL", "sqlite+aiosqlite:////tmp/neya_mc.db")
os.environ.setdefault("BOT_TOKEN", "1:T")
os.environ.setdefault("LLM_API_KEY", "x")

from neya.skills import load_file_skills  # noqa: E402
from neya.skills.base import SkillContext, registry  # noqa: E402


async def main() -> None:
    load_file_skills("local_skills")
    ctx = SkillContext(chat_id=1, user_id=1)
    print(await registry.call("minecraft_status", ctx, {}))


asyncio.run(main())
