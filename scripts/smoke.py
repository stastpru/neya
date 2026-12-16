"""Локальный smoke-тест без Telegram и без сети: БД, память, скиллы, агент, админка.

Запуск: venv/bin/python scripts/smoke.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from types import SimpleNamespace

os.environ.setdefault("BOT_TOKEN", "123:TEST")
os.environ.setdefault("LLM_API_KEY", "sk-test")
os.environ["ADMIN_PASSWORD"] = "smoke-pass"
os.environ["ADMIN_PORT"] = "8099"
os.environ["DB_URL"] = f"sqlite+aiosqlite:///{tempfile.gettempdir()}/neya_smoke.db"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from neya.db import dispose_db, init_db, repo  # noqa: E402
from neya.agent import Agent, AgentRequest  # noqa: E402
from neya.llm import LLMResult  # noqa: E402
from neya.limits import check_user  # noqa: E402
from neya.memory import gather_memories, remember  # noqa: E402
from neya.prompt import build_system_prompt  # noqa: E402
from neya.skills import init_skills, registry, shutdown_skills  # noqa: E402


class FakeLLM:
    """Первым ходом просит инструмент time_now, вторым — отвечает текстом."""

    def __init__(self) -> None:
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1 and kwargs.get("tools"):
            tool_call = SimpleNamespace(
                id="call_1",
                function=SimpleNamespace(name="time_now", arguments="{}"),
            )
            return LLMResult(text="", tool_calls=[tool_call], prompt_tokens=100, completion_tokens=10)
        last_user = next((m for m in reversed(messages) if m["role"] == "user"), {"content": ""})
        tool_output = next((m["content"] for m in reversed(messages) if m["role"] == "tool"), "")
        return LLMResult(
            text=f"Привет! Вижу: {last_user['content'][:40]}. Инструмент сказал: {tool_output[:40]}",
            prompt_tokens=120,
            completion_tokens=30,
        )

    async def stream_chat(self, messages, *, on_delta=None, **kwargs):
        """Эмулируем поток: отдаём текст кусками и возвращаем тот же результат."""
        result = await self.chat(messages, **kwargs)
        if on_delta is not None and result.text:
            step = max(1, len(result.text) // 4)
            for index in range(step, len(result.text), step):
                await on_delta(result.text[:index])
            await on_delta(result.text)
        return result

    async def complete(self, messages, **kwargs):
        return "около | тестовый чат с доброй атмосферой\nчеловек | любит кофе по утрам"

    async def close(self):
        return None


def check(condition: bool, label: str) -> None:
    if not condition:
        raise SystemExit(f"❌ {label}")
    print(f"✅ {label}")


async def test_db_and_memory() -> None:
    await init_db()
    await repo.touch_user(111, "alice", "Алиса")
    await repo.touch_chat(-100500, "Тестовый чат", "supergroup")
    await repo.touch_member(-100500, 111, "Алиса")
    await repo.add_message(-100500, "user", "Привет, Нея!", user_id=111, name="Алиса")
    await repo.add_message(-100500, "assistant", "Привет, Алиса!", name="Нея")

    check(len(await repo.recent_messages(-100500, 10)) == 2, "история сохраняется и читается")

    await remember("Чат любит кофе и мемы про понедельник", scope="chat", chat_id=-100500)
    await remember("Алиса — фронтендер, любит кофе", scope="global", user_id=111)
    local, glob, ids = await gather_memories(chat_id=-100500, query="кофе мемы", user_id=111)
    check(bool(local) and bool(glob) and bool(ids), "память локальная и глобальная находится по ключам")
    check(len(local) <= 6 and all(len(x) < 220 for x in local), "память в промпт попадает компактно")

    # дедупликация
    await remember("Алиса — фронтендер, любит кофе", scope="global", user_id=111)
    all_global = await repo.list_memories("global")
    check(sum(1 for m in all_global if "фронтендер" in m.content) == 1, "дубли памяти не плодятся")


async def test_limits() -> None:
    for _ in range(20):
        await repo.bump_usage(111, "private")
    state = await check_user(111)
    check(not state.allowed and state.used == 20, "дневной лимит 20 срабатывает")

    await repo.set_daily_limit(111, 0)
    state = await check_user(111)
    check(state.allowed, "лимит 0 = безлимит")

    await repo.set_daily_limit(111, None)
    await repo.set_ban(111, True, "тест")
    state = await check_user(111)
    check(not state.allowed and "access denied" in state.reason, "бан блокирует доступ")
    await repo.set_ban(111, False)


async def test_skills() -> None:
    await init_skills()
    names = set(registry.names())
    required = {"time_now", "remember", "recall", "calc", "random_pick", "chat_stats", "usage_today",
                "mood", "coin"}
    check(required <= names, f"скиллы загружены (всего {len(names)}): {sorted(required & names)}")
    check(len(registry.schemas()) == len(names), "у каждого скилла есть JSON-схема")

    from neya.skills.base import SkillContext

    ctx = SkillContext(chat_id=-100500, user_id=111, chat_kind="supergroup")
    calc = await registry.call("calc", ctx, {"expression": "(1200*1.2)/3"})
    check(calc.strip() == "480", f"calc считает: {calc}")
    bad = await registry.call("calc", ctx, {"expression": "__import__('os')"})
    check("не смогла" in bad, "calc не выполняет произвольный код")
    recall = await registry.call("recall", ctx, {"query": "Алиса кофе"})
    check("кофе" in recall.lower(), f"recall ищет в памяти: {recall[:60]}")


async def test_agent() -> None:
    fake = FakeLLM()
    agent = Agent(llm=fake)  # type: ignore[arg-type]
    reply = await agent.respond(
        AgentRequest(
            chat_id=-100500,
            text="Нея, который час?",
            user_id=111,
            chat_kind="supergroup",
            chat_title="Тестовый чат",
            speaker="Алиса",
            mode="group",
        )
    )
    check(fake.calls >= 2, "агент сделал ход с инструментом и финальный ответ")
    check("Инструмент сказал" in reply.text, "результат инструмента дошёл до ответа")
    check(reply.prompt_tokens > 0, "токены учитываются")

    history = await repo.recent_messages(-100500, 10)
    check(any(m.role == "assistant" and "Инструмент" in m.text for m in history), "ответ лёг в историю")

    prompt = build_system_prompt(
        mode="group", chat_title="Тестовый чат", user_label="Алиса",
        memories=["любит кофе"], global_memories=["фронтендер"], tool_names=registry.names(),
    )
    check(len(prompt) < 4500 and "Нея" in prompt and "любит кофе" in prompt, "системный промпт компактный")

    long_req = AgentRequest(chat_id=-100500, text="а" * 5000, user_id=111, mode="private")
    await agent.respond(long_req)
    check(True, "очень длинное сообщение не роняет агента")


async def test_admin_panel() -> None:
    from aiohttp import BasicAuth, ClientSession

    from neya.admin.server import start_admin_server

    runner = await start_admin_server()
    try:
        async with ClientSession() as session:
            async with session.get("http://127.0.0.1:8099/") as resp:
                check(resp.status == 401, "админка без пароля → 401")
            auth = BasicAuth("admin", "smoke-pass")
            async with session.get("http://127.0.0.1:8099/", auth=auth) as resp:
                page = await resp.text()
                check(resp.status == 200 and "админка" in page.lower(), "дашборд открывается с паролем")
                check("Пользователи" in page and "Чаты" in page, "в дашборде есть юзеры и чаты")
            async with session.get("http://127.0.0.1:8099/api/stats", auth=auth) as resp:
                data = await resp.json()
                check(data["users_total"] >= 1, f"API статистики работает: {data['users_total']} юзеров")
            async with session.post(
                "http://127.0.0.1:8099/action/limit",
                data={"user_id": "111", "limit": "5"},
                auth=auth,
                allow_redirects=False,
            ) as resp:
                check(resp.status in (302, 303), "форма лимита принимает POST")
            check(await repo.daily_limit_for(111) == 5, "новый лимит записался в БД")
    finally:
        await runner.cleanup()


async def test_group_logic() -> None:
    from neya.handlers.common import bot_usernames, md_to_html, set_bot_identity
    from neya.handlers.groups import is_addressed

    html_text = md_to_html("**жирный** и `код` и *курсив*")
    check("<b>жирный</b>" in html_text and "<code>код</code>" in html_text, "markdown → HTML для Telegram")
    check("<script>" not in md_to_html("<script>alert(1)</script>"), "HTML из ответа модели экранируется")

    # aiogram 3.x: Bot.username нет — идентичность кэшируем сами (main + active_usernames)
    set_bot_identity(SimpleNamespace(id=999, username="neya_bot", active_usernames=("neya_helper",)))
    names = bot_usernames()
    check({"neya_bot", "neya_helper"} <= names, f"юзернеймы бота кэшируются: {sorted(names)}")

    bot = SimpleNamespace()

    def fake(text: str, reply_from=None):
        return SimpleNamespace(
            text=text,
            caption=None,
            bot=bot,
            from_user=SimpleNamespace(id=111, is_bot=False, first_name="Алиса", username="alice"),
            reply_to_message=SimpleNamespace(from_user=reply_from) if reply_from else None,
        )

    check(is_addressed(fake("Нея, привет!")), "обращение по имени распознаётся")
    check(is_addressed(fake("смотри @neya_bot тут")), "упоминание @username распознаётся")
    check(is_addressed(fake("эй @neya_helper")), "упоминание второго юзернейма распознаётся")
    check(
        is_addressed(fake("а что думаешь?", SimpleNamespace(id=999, is_bot=True, username="neya_bot"))),
        "реплай на сообщение Неи распознаётся (по id)",
    )
    check(
        not is_addressed(fake("да, согласен", SimpleNamespace(id=555, is_bot=True, username="other_bot"))),
        "реплай на другого бота не считается обращением",
    )
    check(not is_addressed(fake("просто болтаем о погоде")), "обычная болтовня без обращения не триггерит ответ")


async def test_streaming_and_rich() -> None:
    from neya.richtext import build_rich_message, looks_rich

    check(build_rich_message("## Заголовок\n\n- пункт") is not None, "rich-сообщение собирается из markdown")
    check(build_rich_message("   ") is None, "пустой текст не превращается в rich")
    check(looks_rich("```python\nprint(1)\n```"), "блок кода распознаётся как rich")
    check(looks_rich("а" * 400), "длинный текст уходит rich-сообщением")
    check(not looks_rich("короткая фраза"), "короткая фраза остаётся обычным сообщением")

    agent = Agent(llm=FakeLLM())
    deltas: list[str] = []

    async def on_delta(text: str) -> None:
        deltas.append(text)

    reply = await agent.respond(
        AgentRequest(chat_id=-100500, text="расскажи про стрим", user_id=111, mode="private"),
        on_delta=on_delta,
    )
    check(len(deltas) >= 2, f"стриминг отдаёт текст частями: {len(deltas)}")
    check(deltas[-1] == reply.text, "последний кусок стрима совпадает с финальным ответом")


async def main() -> None:
    await test_db_and_memory()
    await test_limits()
    await test_skills()
    await test_agent()
    await test_group_logic()
    await test_streaming_and_rich()
    await test_admin_panel()
    await shutdown_skills()
    await dispose_db()
    print("\n🎉 все проверки прошли")


if __name__ == "__main__":
    asyncio.run(main())
