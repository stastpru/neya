"""Каркас скиллов: скилл = описание для модели + async-функция."""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)


@dataclass
class SkillContext:
    """Всё, что нужно скиллу про текущий вызов."""

    chat_id: int
    user_id: int | None = None
    chat_kind: str = "private"
    chat_title: str | None = None
    username: str | None = None
    is_admin: bool = False
    message_text: str = ""
    bot: Any = None
    extras: dict = field(default_factory=dict)


@dataclass
class Skill:
    name: str
    description: str
    parameters: dict
    func: Callable[..., Awaitable[str]]
    source: str = "builtin"  # builtin / local / mcp

    def schema(self) -> dict:
        return {
            "name": self.name,
            "description": self.description[:1024],
            "parameters": self.parameters or {"type": "object", "properties": {}},
        }


class SkillRegistry:
    def __init__(self) -> None:
        self._skills: dict[str, Skill] = {}

    def add(self, skill: Skill, *, override: bool = False) -> None:
        if skill.name in self._skills and not override:
            log.warning("Скилл %s уже зарегистрирован — пропускаю", skill.name)
            return
        self._skills[skill.name] = skill

    def remove_prefix(self, prefix: str) -> None:
        for name in [n for n in self._skills if n.startswith(prefix)]:
            self._skills.pop(name, None)

    def get(self, name: str) -> Skill | None:
        return self._skills.get(name)

    def all(self) -> list[Skill]:
        return list(self._skills.values())

    def names(self) -> list[str]:
        return sorted(self._skills)

    def schemas(self) -> list[dict]:
        return [s.schema() for s in self._skills.values()]

    async def call(self, name: str, ctx: SkillContext, arguments: dict) -> str:
        skill = self._skills.get(name)
        if skill is None:
            return f"Ошибка: инструмент {name} не найден."
        try:
            if inspect.iscoroutinefunction(skill.func):
                result = await skill.func(ctx, **arguments)
            else:
                result = skill.func(ctx, **arguments)  # type: ignore[assignment]
            return str(result)[:2000]
        except TypeError as exc:
            log.warning("Скилл %s: неверные аргументы %s (%s)", name, arguments, exc)
            return f"Ошибка аргументов: {exc}"
        except Exception as exc:  # noqa: BLE001
            log.exception("Скилл %s упал", name)
            return f"Инструмент {name} вернул ошибку: {exc}"


registry = SkillRegistry()


def skill(
    name: str,
    description: str,
    parameters: dict | None = None,
    *,
    source: str = "builtin",
) -> Callable[[Callable[..., Awaitable[str]]], Callable[..., Awaitable[str]]]:
    """Декоратор: @skill("time_now", "Текущее время", {"type": "object", "properties": {}})"""

    def wrapper(func: Callable[..., Awaitable[str]]):
        registry.add(
            Skill(
                name=name,
                description=description,
                parameters=parameters or {"type": "object", "properties": {}},
                func=func,
                source=source,
            )
        )
        return func

    return wrapper
