"""Rich-сообщения Telegram (Bot API 9.x): markdown → InputRichMessage.

Обычные сообщения умеют только жирный/курсив/код. Rich-сообщения понимают
заголовки, списки, цитаты, таблицы и блоки кода — то, что модель и так пишет
в markdown. Поэтому конвертировать дерево вручную не нужно: отдаём markdown
как есть, а Telegram рендерит его сам.

Если провайдер/клиент rich не поддерживает — вызывающий код откатывается на
обычное HTML-сообщение (см. handlers/common.py).
"""

from __future__ import annotations

import logging
import re

from aiogram.types import InputRichMessage

log = logging.getLogger(__name__)

# признак того, что сообщение что-то теряет без rich-рендера
_RICH_HINTS = (
    re.compile(r"^```", re.MULTILINE),          # блок кода
    re.compile(r"^#{1,6}\s+\S", re.MULTILINE),  # заголовок
    re.compile(r"^\s*[-*+]\s+\S", re.MULTILINE),  # список
    re.compile(r"^\s*>\s+\S", re.MULTILINE),    # цитата
    re.compile(r"^\s*\|.+\|", re.MULTILINE),    # таблица
    re.compile(r"^---+$", re.MULTILINE),        # разделитель
)

# символы, которые rich-парсер Telegram трактует как разметку
_ESCAPE_HTML_TAG = re.compile(r"</?(?:script|style|iframe)\b[^>]*>", re.IGNORECASE)


def looks_rich(text: str, min_chars: int = 320) -> bool:
    """Стоит ли отправлять это rich-сообщением, а не обычным текстом."""
    text = (text or "").strip()
    if not text:
        return False
    if len(text) >= max(min_chars, 1):
        return True
    return any(pattern.search(text) for pattern in _RICH_HINTS)


def _sanitize(markdown: str) -> str:
    """Убираем то, что может сломать парсер, не трогая полезную разметку."""
    text = _ESCAPE_HTML_TAG.sub("", markdown or "")
    # более 4 подряд идущих переводов строки Telegram рендерит как пустоту — сжимаем
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    return text.strip()


def build_rich_message(markdown: str) -> InputRichMessage | None:
    """Собрать InputRichMessage или None, если разметка не проходит валидацию."""
    text = _sanitize(markdown)
    if not text:
        return None
    try:
        return InputRichMessage(markdown=text)
    except Exception:  # noqa: BLE001 — rich не должен ломать обычный ответ
        log.debug("rich-сообщение не собралось, откат на HTML", exc_info=True)
        return None
