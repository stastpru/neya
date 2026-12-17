"""Конфигурация из .env (pydantic-settings)."""

from functools import lru_cache
from typing import List

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Telegram
    bot_token: str = ""
    # Пусто = официальный api.telegram.org. Иначе свой Bot API (прокси/локальный сервер),
    # например https://hermes-telegram-proxy.stasbombit4.workers.dev
    telegram_api_base: str = ""
    # храним строкой: pydantic-settings не умеет парсить пустой List[int] из .env
    admin_ids_raw: str = Field(default="", validation_alias=AliasChoices("ADMIN_IDS", "admin_ids"))

    # LLM
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_summary_model: str = ""
    llm_max_tokens: int = 700
    llm_temperature: float = 0.8
    llm_timeout: int = 90

    # DB
    db_url: str = "sqlite+aiosqlite:///neya.db"

    # Память / экономия токенов
    history_max_messages: int = 20
    context_char_budget: int = 9000
    memory_top_k: int = 6
    global_memory_enabled: bool = True
    reflect_every: int = 14
    # Пассивный контекст: обычная болтовня в группах/комментариях сохраняется в историю,
    # чтобы случайные реплики и комментарии понимали, о чём речь.
    passive_context: bool = True
    passive_context_chars: int = 400
    comment_history_messages: int = 8
    comment_char_budget: int = 2200

    # Лимиты
    default_daily_limit: int = 20
    default_random_reply_chance: float = 0.03

    # Админка
    admin_host: str = "127.0.0.1"
    admin_port: int = 8000
    admin_login: str = "admin"
    admin_password: str = "change-me"

    # Rich-сообщения (markdown) для длинных ответов
    rich_messages: bool = True
    rich_min_chars: int = 320
    # Ответ несколькими сообщениями подряд (модель решает сама, маркер [[msg]])
    multi_message: bool = True
    multi_message_max: int = 3
    multi_message_pause: float = 1.2
    # Скилл связи с админом: кулдаун в секундах на одного пользователя
    contact_admin_cooldown: int = 120

    # Сетевые скиллы: web_fetch и github_api
    web_timeout: int = 15
    web_max_bytes: int = 2_000_000
    github_token: str = ""
    github_api_base: str = "https://api.github.com"

    @property
    def telegram_base_url(self) -> str:
        """Bot API base без хвостового слэша; пусто — официальный сервер."""
        return (self.telegram_api_base or "").strip().rstrip("/")

    timezone: str = "Europe/Moscow"

    @field_validator("admin_ids_raw", mode="before")
    @classmethod
    def _stringify_ids(cls, value):
        if value is None:
            return ""
        if isinstance(value, (list, tuple, set)):
            return ",".join(str(v) for v in value)
        return str(value)

    @property
    def admin_ids(self) -> List[int]:
        out: List[int] = []
        for part in self.admin_ids_raw.replace(";", ",").split(","):
            part = part.strip().lstrip("@")
            if part.lstrip("-").isdigit():
                out.append(int(part))
        return out

    @field_validator("llm_summary_model", mode="before")
    @classmethod
    def _summary_model(cls, value):
        return value or ""

    @property
    def summary_model(self) -> str:
        return self.llm_summary_model or self.llm_model

    @property
    def is_admin(self) -> List[int]:
        return list(self.admin_ids)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
