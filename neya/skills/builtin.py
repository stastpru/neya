"""Встроенные скиллы Неи. Каждый — маленькая async-функция с JSON-схемой."""

from __future__ import annotations

import ast
import operator
import random
from datetime import datetime
from zoneinfo import ZoneInfo

from neya.config import get_settings
from neya.db import repo
from neya.memory import remember
from neya.skills.base import SkillContext, registry, skill

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
    ast.USub: operator.neg,
    ast.FloorDiv: operator.floordiv,
}


def _safe_eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.operand))
    raise ValueError("unsupported expression")


@skill("time_now", "Текущие дата и время в часовом поясе бота.", {"type": "object", "properties": {}})
async def time_now(ctx: SkillContext) -> str:
    try:
        now = datetime.now(ZoneInfo(get_settings().timezone))
    except Exception:
        now = datetime.now()
    return now.strftime("%d.%m.%Y %H:%M, %A")


@skill(
    "remember",
    "Запомнить факт. scope=chat — только для этого чата, scope=global — о человеке/навсегда для всех чатов.",
    {
        "type": "object",
        "properties": {
            "content": {"type": "string", "description": "Факт одной короткой фразой, от третьего лица."},
            "scope": {"type": "string", "enum": ["chat", "global"], "default": "chat"},
            "kind": {"type": "string", "enum": ["fact", "preference", "summary"], "default": "fact"},
            "importance": {"type": "integer", "minimum": 1, "maximum": 5, "default": 3},
        },
        "required": ["content"],
    },
)
async def remember_skill(ctx: SkillContext, content: str, scope: str = "chat", kind: str = "fact", importance: int = 3) -> str:
    ok = await remember(
        content,
        scope=scope,
        chat_id=ctx.chat_id,
        user_id=ctx.user_id if scope == "global" else None,
        kind=kind,
        importance=importance,
    )
    return "запомнила" if ok else "такое уже есть в памяти"


@skill(
    "recall",
    "Поискать в памяти (истории чата и общих знаниях о людях).",
    {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "Ключевые слова запроса."}},
        "required": ["query"],
    },
)
async def recall_skill(ctx: SkillContext, query: str) -> str:
    local = await repo.search_memories(query, "chat", ctx.chat_id, limit=5)
    if not local:
        return "ничего не нашла"
    return "\n".join(f"- {row.content}" for row in local)


@skill(
    "chat_stats",
    "Статистика текущего чата: сколько сообщений, когда последняя активность.",
    {"type": "object", "properties": {}},
)
async def chat_stats_skill(ctx: SkillContext) -> str:
    chat = await repo.get_chat(ctx.chat_id)
    if chat is None:
        return "чат ещё не в базе"
    return f"сообщений в базе: {chat.messages_total}, тип: {chat.kind}"


@skill(
    "calc",
    "Посчитать арифметическое выражение (только числа и + - * / ** %).",
    {
        "type": "object",
        "properties": {"expression": {"type": "string", "description": "Например: (1200*1.2)/3"}},
        "required": ["expression"],
    },
)
async def calc_skill(ctx: SkillContext, expression: str) -> str:
    try:
        value = _safe_eval(ast.parse(expression.replace(",", "."), mode="eval"))
    except Exception:  # noqa: BLE001
        return "не смогла посчитать это выражение"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return f"{value}"


@skill(
    "random_pick",
    "Случайно выбрать один вариант из списка (кубик, жребий).",
    {
        "type": "object",
        "properties": {"options": {"type": "array", "items": {"type": "string"}, "minItems": 2}},
        "required": ["options"],
    },
)
async def random_pick_skill(ctx: SkillContext, options: list[str]) -> str:
    if not options:
        return "нечего выбирать"
    return random.choice(options)


@skill("usage_today", "Сколько запросов сегодня осталось у собеседника.", {"type": "object", "properties": {}})
async def usage_today_skill(ctx: SkillContext) -> str:
    if ctx.user_id is None:
        return "не знаю, кто спрашивает"
    used = await repo.get_usage(ctx.user_id, "private")
    limit = await repo.daily_limit_for(ctx.user_id)
    return f"использовано {used} из {limit}"


def register_builtin_skills() -> None:
    """Регистрация идёт декораторами при импорте; здесь только проверка целостности."""
    required = {"time_now", "remember", "recall", "chat_stats", "calc", "random_pick", "usage_today"}
    missing = required - set(registry.names())
    if missing:
        raise RuntimeError(f"встроенные скиллы не зарегистрированы: {sorted(missing)}")
