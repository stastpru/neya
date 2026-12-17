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
os.environ.setdefault("ADMIN_IDS", "1001,1002")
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
        self.seen: list[list[dict]] = []  # что модель реально получила

    async def chat(self, messages, **kwargs):
        self.calls += 1
        self.seen.append(messages)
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
    check(
        len(prompt) < 7000 and "Нея" in prompt and "любит кофе" in prompt,
        f"системный промпт компактный ({len(prompt)} симв. ≈ {len(prompt) // 4} токенов)",
    )

    long_req = AgentRequest(chat_id=-100500, text="а" * 5000, user_id=111, mode="private")
    await agent.respond(long_req)
    check(True, "очень длинное сообщение не роняет агента")


async def test_context_modes() -> None:
    """Случайная реплика и автокомментарий должны видеть разговор, а не только себя."""
    from neya.handlers.common import save_context_message

    group_chat = -100777
    await repo.clear_history(group_chat)
    await repo.add_message(group_chat, "user", "обсуждаем сервер threadcraft", user_id=222, name="Алиса")
    await repo.add_message(group_chat, "user", "да, там 40 слотов", user_id=333, name="Боб")

    fake = FakeLLM()
    await Agent(llm=fake).respond(  # type: ignore[arg-type]
        AgentRequest(chat_id=group_chat, text="а сколько там слотов?", user_id=111,
                     chat_kind="supergroup", speaker="Алиса", mode="group")
    )
    seen = " ".join(m["content"] or "" for m in fake.seen[-1] if m["role"] in ("user", "assistant"))
    check("threadcraft" in seen, "случайная реплика видит контекст чата")
    check("Боб" in seen, "в контексте видны авторы реплик")

    # пассивный контекст пишется нормализованно и с автором
    from types import SimpleNamespace

    msg = SimpleNamespace(
        chat=SimpleNamespace(id=-100999),
        from_user=SimpleNamespace(id=222, username="alice", first_name="Алиса", is_bot=False),
    )
    await save_context_message(msg, "  обычная   болтовня  ")
    rows = await repo.recent_messages(-100999, 5)
    check(bool(rows) and rows[-1].text == "обычная болтовня", "пассивная реплика ложится в историю")
    check("Алиса" in (rows[-1].name or ""), "у пассивного контекста есть автор")

    # комментарий: история включена, в историю пишется пост, а не инструкция
    comment_chat = -100888
    await repo.clear_history(comment_chat)
    await repo.add_message(comment_chat, "user", "Пост из канала «Тест»: вышло обновление", name="пост")
    await repo.add_message(comment_chat, "assistant", "Круто, ждём!", name="Нея")

    fake2 = FakeLLM()
    await Agent(llm=fake2).respond(  # type: ignore[arg-type]
        AgentRequest(
            chat_id=comment_chat,
            text="Пост из канала «Тест»: новый сезон\n---\nтекст\n---\nНапиши короткий живой комментарий.",
            mode="comment",
            use_tools=False,
            history_text="Пост из канала «Тест»: новый сезон",
            history_name="пост",
        )
    )
    seen2 = " ".join(m["content"] or "" for m in fake2.seen[-1] if m["role"] in ("user", "assistant"))
    check("вышло обновление" in seen2, "комментарий видит прошлые посты чата")
    check("Круто, ждём" in seen2, "комментарий видит свои прошлые комментарии")
    saved = [r.text for r in await repo.recent_messages(comment_chat, 10) if r.name == "пост"]
    check(any("новый сезон" in t for t in saved), "в историю пишется текст поста")
    check(all("Напиши короткий" not in t for t in saved), "инструкция промпта в историю не попадает")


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


async def test_net_skills_offline() -> None:
    """Сетевые скиллы: проверяем защиту и разбор — без выхода в интернет."""
    import sys

    from neya.skills.base import SkillContext, registry

    ctx = SkillContext(chat_id=1, user_id=1)

    refused = await registry.call("web_fetch", ctx, {"url": "http://127.0.0.1:8000/admin"})
    check("Отказ" in refused, "web_fetch не пускает в localhost (админка бота под защитой)")

    refused = await registry.call("web_fetch", ctx, {"url": "http://169.254.169.254/latest/meta-data/"})
    check("Отказ" in refused, "web_fetch не пускает в cloud metadata")

    refused = await registry.call("web_fetch", ctx, {"url": "ftp://example.com/x"})
    check("Отказ" in refused, "web_fetch пускает только http/https")

    bad_method = await registry.call("web_fetch", ctx, {"url": "https://example.com", "method": "TRACE"})
    check("не поддерживается" in bad_method, "неизвестный HTTP-метод отклоняется до запроса")

    web = sys.modules["neya_local_skill_web"]
    text = web._html_to_text(
        "<html><head><title>Заголовок</title><style>p{}</style></head>"
        "<body><p>Привет &amp; пока</p><script>alert(1)</script></body></html>"
    )
    check("Привет & пока" in text and "<" not in text and "alert" not in text, "HTML чистится до текста")

    rendered = web._render(b'{"b": 1, "a": [1, 2]}', "application/json")
    check(rendered == '{"b":1,"a":[1,2]}', "JSON пережимается в компактную строку")

    gh = sys.modules["neya_local_skill_github"]
    check(
        gh._clean_path("https://api.github.com/repos/o/r") == "repos/o/r",
        "github_api принимает и полный URL, и путь",
    )
    compact = gh._fit(
        {
            "total_count": 2,
            "items": [
                {"full_name": "o/r", "stargazers_count": 5, "url": "https://api.github.com/very/long"},
                {"full_name": "a/b", "stargazers_count": 1},
            ],
        }
    )
    check("o/r" in compact and "api.github.com/very/long" not in compact, "github_api режет мусорные поля")

    empty = await registry.call("github_api", ctx, {"path": ""})
    check("Нужен путь" in empty, "github_api без пути подсказывает формат")


async def test_multi_message_and_contact() -> None:
    """Разбивка ответа на сообщения и передача сообщений админам (без Telegram)."""
    from neya.config import get_settings
    from neya.multimsg import MARKER, split_reply, strip_markers
    from neya.skills.base import SkillContext, registry

    check(split_reply("одна мысль") == ["одна мысль"], "обычный ответ остаётся одним сообщением")
    parts = split_reply(f"привет{MARKER}как дела{MARKER}я тут рядом")
    check(len(parts) == 3 and parts[0] == "привет", "маркер делит ответ на три сообщения")
    check(strip_markers(f"a{MARKER}b") == "a b", "маркер вычищается из истории")
    check(len(split_reply("1[[msg]]2[[msg]]3[[msg]]4[[msg]]5", max_parts=3)) == 3, "лишние части склеиваются")

    class FakeBot:
        def __init__(self) -> None:
            self.sent: list[tuple[int, str]] = []

        async def send_message(self, chat_id, text, **kwargs):
            self.sent.append((chat_id, text))

    fake = FakeBot()
    ctx = SkillContext(chat_id=-1001, user_id=555, chat_kind="group", chat_title="Тест", bot=fake)
    answer = await registry.call("contact_admin", ctx, {"text": "Прошу разбан, я не спамер"})
    check(len(fake.sent) == len(get_settings().admin_ids), "сообщение ушло каждому админу из env")
    check("555" in fake.sent[0][1] and "разбан" in fake.sent[0][1], "админ видит автора и суть")
    check("Передала" in answer, "модель получает подтверждение доставки")

    again = await registry.call("contact_admin", ctx, {"text": "и ещё раз"})
    check("Слишком часто" in again, "кулдаун не даёт спамить админов")

    empty = await registry.call("contact_admin", SkillContext(chat_id=1, user_id=9), {"text": "  "})
    check("пустое" in empty.lower(), "пустое сообщение не передаётся")

    no_bot = await registry.call(
        "contact_admin", SkillContext(chat_id=1, user_id=777), {"text": "тест без бота"}
    )
    check("нет доступа" in no_bot, "без бота скилл честно сообщает об ошибке")


async def test_rich_messages() -> None:
    from neya.richtext import build_rich_message, looks_rich

    check(build_rich_message("## Заголовок\n\n- пункт") is not None, "rich-сообщение собирается из markdown")
    check(build_rich_message("   ") is None, "пустой текст не превращается в rich")
    check(looks_rich("```python\nprint(1)\n```"), "блок кода распознаётся как rich")
    check(looks_rich("а" * 400), "длинный текст уходит rich-сообщением")
    check(not looks_rich("короткая фраза"), "короткая фраза остаётся обычным сообщением")


async def main() -> None:
    await test_db_and_memory()
    await test_limits()
    await test_skills()
    await test_agent()
    await test_group_logic()
    await test_context_modes()
    await test_net_skills_offline()
    await test_multi_message_and_contact()
    await test_rich_messages()
    await test_admin_panel()
    await shutdown_skills()
    await dispose_db()
    print("\n🎉 все проверки прошли")


if __name__ == "__main__":
    asyncio.run(main())
