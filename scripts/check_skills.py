"""Смоук: ядро грузит скиллы, включая minecraft_status, и не падает."""

from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DB_URL", "sqlite+aiosqlite:////tmp/neya_mc.db")
os.environ.setdefault("BOT_TOKEN", "1:T")
os.environ.setdefault("LLM_API_KEY", "x")

from neya.skills import init_skills, registry, shutdown_skills  # noqa: E402


async def main() -> None:
    await init_skills()
    names = registry.names()
    print("всего скиллов:", len(names))
    print("minecraft:", "minecraft_status" in names)
    print("схема:", registry.get("minecraft_status").schema()["description"])
    await shutdown_skills()


asyncio.run(main())
