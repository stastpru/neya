"""Пример пользовательского скилла.

Просто положи .py в local_skills/ — ядро подхватит его при старте.
Скилл = описание для модели + async-функция (ctx, **аргументы) -> str.
"""

from __future__ import annotations

import random

from neya.skills.base import SkillContext, skill


@skill(
    "mood",
    "Настроение Неи прямо сейчас — если спросят, как у неё дела.",
    {"type": "object", "properties": {}},
)
async def mood_skill(ctx: SkillContext) -> str:
    variants = [
        "бодрая, будто выспалась на неделю вперёд",
        "слегка сонная, но в целом довольная",
        "в философском настроении",
        "готова болтать обо всём",
    ]
    return random.choice(variants)


@skill(
    "coin",
    "Подбросить монетку: орёл или решка.",
    {"type": "object", "properties": {}},
)
async def coin_skill(ctx: SkillContext) -> str:
    return random.choice(["орёл", "решка"])
