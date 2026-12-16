"""Лимиты и баны.

Политика:
* личка и явные обращения в группах — считаются в дневной лимит (по умолчанию 20/сутки);
* случайные реплики и авто-комментарии к постам — без лимита (только статистика);
* бан блокирует всё, включая авто-комментарии.
"""

from __future__ import annotations

from dataclasses import dataclass

from neya.db import repo
from neya.config import get_settings

COUNTED_SCOPES = {"private", "group"}


@dataclass
class LimitState:
    allowed: bool
    used: int
    limit: int
    reason: str = ""

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)


async def check_user(user_id: int) -> LimitState:
    user = await repo.get_user(user_id)
    if user is not None and user.is_banned:
        reason = f" ({user.ban_reason})" if user.ban_reason else ""
        return LimitState(False, 0, 0, f"access denied{reason}")

    limit = await repo.daily_limit_for(user_id)
    used = await repo.get_usage(user_id, "private") + await repo.get_usage(user_id, "group")
    if limit > 0 and used >= limit:
        return LimitState(False, used, limit, "limit reached")
    return LimitState(True, used, limit)


async def consume(user_id: int, scope: str = "private") -> None:
    """Списываем запрос, если он лимитируемый."""
    if scope in COUNTED_SCOPES:
        await repo.bump_usage(user_id, scope)
    else:
        await repo.bump_usage(user_id, scope)


async def note_unlimited(user_id: int, scope: str) -> None:
    """Статистика без влияния на лимит (random/post)."""
    await repo.bump_usage(user_id, scope)


def is_limited(scope: str) -> bool:
    return scope in COUNTED_SCOPES


def default_random_chance() -> float:
    return get_settings().default_random_reply_chance
