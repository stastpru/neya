"""Подключение всех роутеров к диспетчеру."""

from __future__ import annotations

from aiogram import Dispatcher

from neya.handlers import admin, comments, groups, private


def setup_routers(dp: Dispatcher) -> None:
    # порядок важен: админ-команды и группы раньше личных catch-all
    dp.include_router(admin.router)
    dp.include_router(comments.router)
    dp.include_router(groups.router)
    dp.include_router(private.router)


__all__ = ["setup_routers"]
