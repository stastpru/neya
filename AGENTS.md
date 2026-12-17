# Нея — заметки для будущих сессий

## Запуск
- `venv` уже создан: `. venv/bin/activate && set -a && source .env && set +a && venv/bin/python bot.py`
- Dev-сервер бота: `start_dev_server` с командой `. venv/bin/activate && set -a && source .env && set +a && venv/bin/python bot.py` (long-polling, порт не слушается).
- Проверка без Telegram и без сети: `venv/bin/python scripts/smoke.py` (БД, память, лимиты, скиллы, агент с мок-LLM, веб-админка).
- Проверка сборки роутеров: `venv/bin/python scripts/check_wiring.py`.

## Подводные камни
- В песочнице НЕТ доступа к `api.telegram.org` и к LLM-провайдеру: `bot.me()` отваливается по таймауту, поллинг не получает апдейты. Это не баг кода.
- Версии зафиксированы: `openai==3.71.0` + `httpx==0.29.0`. Старый `openai` 1.54 падает с `TypeError: AsyncClient.__init__() got an unexpected keyword argument 'proxies'`.
- SQLite `lower()` не знает кириллицу — дедуп памяти сделан через `Memory.fingerprint` (sha1 нормализованного текста), не через `func.lower`.
- pydantic-settings не парсит пустой `List[int]` из `.env` — `ADMIN_IDS` хранится строкой в `Settings.admin_ids_raw`, а `Settings.admin_ids` — property.
- Схема sqlite мигрируется вручную в `neya/db/base.py::_sqlite_migrate` (без alembic): при добавлении колонки допиши её туда.
- Лимит `0` = безлимит (см. `neya/limits.py`), лимит проверяется только для scope `private`/`group`; `random`/`post` — только статистика.
- Контекст в группах/комментариях: `save_context_message` пишет обычную болтовню в историю (`PASSIVE_CONTEXT`), иначе случайные реплики рождались без понимания разговора. Для адресованных реплик историю пишет сам агент (`Agent._save_user_message`), пассивно — только когда бот молчит, чтобы не было дублей. Комментарии сохраняют в историю текст поста (`history_text`), а не промпт-инструкцию.
- Персона-промпт (`neya/prompt.py`) весит ~6.2k символов (≈1.5k токенов) на каждый запрос — это осознанный выбор характера, а не мусор; порог в `scripts/smoke.py` стоит под него.

## Расширение
- Новый скилл: файл в `local_skills/` с `@skill(...)` из `neya.skills` — подхватывается при старте.
- `local_skills/minecraft.py` — скилл `minecraft_status`: пинг `threadcraft.mristr.fun:25565` через SLP (чистый asyncio+struct). Сервер отвечает только на handshake с protocol `-1` («любая версия»), с конкретной версией молчит — отсюда `PROTOCOL_ATTEMPTS = (-1, 765)`. Тесты: `scripts/test_minecraft.py` (фейковый сервер), `scripts/ping_real.py` (вживую), `scripts/check_skills.py` (загрузка ядром).
- MCP: `mcp.json` → `{"servers": {"name": {"command": ..., "args": [...]}}}`, инструменты регистрируются как `mcp_<server>_<tool>`.
- `local_skills/web.py` — скилл `web_fetch`: httpx, GET/POST/PUT/PATCH/DELETE, HTML чистится до текста, JSON пережимается, вывод ≤1500 симв. Защита от SSRF: литеральные приватные/loopback/link-local IP и cloud metadata блокируются всегда; имена резолвятся и блокируются только на loopback/link-local. Приватные диапазоны после резолва НЕ режутся: в песочнице внешний трафик идёт через прокси-пул `198.18.0.0/15`, иначе запросы ломались бы.
- `local_skills/github.py` — скилл `github_api`: только чтение (GET), путь после `api.github.com` (полный URL тоже принимается), токен из `GITHUB_TOKEN` (без него 60 запросов/час). Ответ прогоняется через `_pick`/`_fit`: уменьшаем число элементов, а не режем JSON посередине.
- Проверка сетевых скиллов вживую: `venv/bin/python scripts/test_net_skills.py` (в `smoke.py` — только офлайн-проверки защиты и разбора).
- Многосообщенческий ответ: `neya/multimsg.py` (`[[msg]]` → куски), инструкция модели — `MULTI_HINT` в `neya/prompt.py`, отправка и паузы — `answer_with_agent` в `neya/handlers/common.py`. История всегда хранит текст без маркера (`strip_markers`). Стриминга ответа нет: `DraftStreamer`, `LLMClient.stream_chat` и флаги `STREAMING`/`STREAM_INTERVAL` удалены — ответ приходит целиком, затем дробится на сообщения.
- `local_skills/contact_admin.py` — скилл `contact_admin`: шлёт сообщение каждому id из `ADMIN_IDS` через `ctx.bot` (бот проброшен из `answer_with_agent` в `AgentRequest.bot` → `SkillContext.bot`). Кулдаун в памяти процесса, при рестарте сбрасывается.
- Промпт/характер: `neya/prompt.py`; бюджет токенов: переменные `HISTORY_MAX_MESSAGES`, `CONTEXT_CHAR_BUDGET`, `MEMORY_TOP_K`, `REFLECT_EVERY`.
