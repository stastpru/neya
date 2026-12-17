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

## Расширение
- Новый скилл: файл в `local_skills/` с `@skill(...)` из `neya.skills` — подхватывается при старте.
- `local_skills/minecraft.py` — скилл `minecraft_status`: пинг `threadcraft.mristr.fun:25565` через SLP (чистый asyncio+struct). Сервер отвечает только на handshake с protocol `-1` («любая версия»), с конкретной версией молчит — отсюда `PROTOCOL_ATTEMPTS = (-1, 765)`. Тесты: `scripts/test_minecraft.py` (фейковый сервер), `scripts/ping_real.py` (вживую), `scripts/check_skills.py` (загрузка ядром).
- MCP: `mcp.json` → `{"servers": {"name": {"command": ..., "args": [...]}}}`, инструменты регистрируются как `mcp_<server>_<tool>`.
- Промпт/характер: `neya/prompt.py`; бюджет токенов: переменные `HISTORY_MAX_MESSAGES`, `CONTEXT_CHAR_BUDGET`, `MEMORY_TOP_K`, `REFLECT_EVERY`.
