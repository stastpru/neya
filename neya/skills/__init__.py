"""Пакет скиллов: реестр, загрузка пользовательских скиллов и MCP."""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

from neya.skills.base import Skill, SkillContext, registry, skill

log = logging.getLogger(__name__)


def load_file_skills(directory: str | Path = "local_skills") -> int:
    """Каждый .py в local_skills/ — обычный модуль со @skill(...). Подхватывается без правок ядра."""
    path = Path(directory)
    if not path.exists():
        return 0
    loaded = 0
    for file in sorted(path.glob("*.py")):
        if file.name.startswith("_"):
            continue
        module_name = f"neya_local_skill_{file.stem}"
        try:
            spec = importlib.util.spec_from_file_location(module_name, file)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
            loaded += 1
            log.info("скилл-файл подключён: %s", file.name)
        except Exception:  # noqa: BLE001 — плохой скилл не должен ронять бота
            log.exception("не удалось загрузить скилл %s", file.name)
    return loaded


async def init_skills() -> None:
    from neya.skills import builtin  # noqa: F401 — регистрация через декораторы

    builtin.register_builtin_skills()
    load_file_skills()

    try:
        from neya.mcp import init_mcp

        await init_mcp()
    except Exception:  # noqa: BLE001
        log.exception("MCP не инициализирован")


async def shutdown_skills() -> None:
    try:
        from neya.mcp import shutdown_mcp

        await shutdown_mcp()
    except Exception:  # noqa: BLE001
        pass


__all__ = ["Skill", "SkillContext", "registry", "skill", "init_skills", "shutdown_skills", "load_file_skills"]
