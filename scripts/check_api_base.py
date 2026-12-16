"""Проверка подмены Bot API: конфиг → сессия aiogram. Без сети."""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> None:
    os.environ["TELEGRAM_API_BASE"] = "https://hermes-telegram-proxy.stasbombit4.workers.dev/"
    for key in ("TELEGRAM_API_BASE",):
        os.environ.setdefault(key, "")

    from neya.config import Settings

    settings = Settings()
    print("base из .env:", repr(settings.telegram_api_base))
    print("нормализованный:", repr(settings.telegram_base_url))

    os.environ["TELEGRAM_API_BASE"] = "https://hermes-telegram-proxy.stasbombit4.workers.dev"
    settings = Settings()
    import bot as entry

    session = entry.build_session(settings)
    assert session is not None, "сессия не создалась"
    print("bot url:", session.api.base)
    print("file url:", session.api.file)

    os.environ["TELEGRAM_API_BASE"] = ""
    assert entry.build_session(Settings()) is None, "пустой base должен давать официальный сервер"
    print("пустой base → официальный api.telegram.org: ok")

    os.environ["TELEGRAM_API_BASE"] = "hermes-telegram-proxy.stasbombit4.workers.dev"
    assert entry.build_session(Settings()) is None, "без схемы прокси игнорируется"
    print("base без http(s) → безопасный откат: ok")


if __name__ == "__main__":
    main()
