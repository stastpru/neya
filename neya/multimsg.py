"""Разбивка ответа на несколько сообщений — как это делает живой человек.

Модель иногда пишет «одна мысль — одно сообщение» и разделяет части маркером.
Здесь маркер распознаётся, куски чистятся, а лишние склеиваются, чтобы бот
не засыпал чат очередью из десяти реплик.
"""

from __future__ import annotations

import re

# маркер, которым модель разделяет сообщения (регистр и пробелы не важны)
MARKER = "[[msg]]"
_MARKER_RE = re.compile(r"\s*(?:\[\[\s*msg\s*\]\]|<msg>|§§)\s*", re.IGNORECASE)
_SPACES_RE = re.compile(r"[ \t]{2,}")


def has_marker(text: str) -> bool:
    return bool(_MARKER_RE.search(text or ""))


def split_reply(text: str, max_parts: int = 3) -> list[str]:
    """Ответ → список сообщений. Пустые куски выбрасываются, лишние склеиваются."""
    raw = (text or "").strip()
    if not raw:
        return []
    parts = [_SPACES_RE.sub(" ", p.strip()) for p in _MARKER_RE.split(raw)]
    parts = [p for p in parts if p]
    if not parts:
        return []
    limit = max(1, int(max_parts))
    if len(parts) > limit:
        parts = parts[: limit - 1] + [" ".join(parts[limit - 1 :])]
    return parts


def strip_markers(text: str) -> str:
    """Текст без маркеров — для истории и логов."""
    cleaned = _MARKER_RE.sub(" ", text or "")
    return _SPACES_RE.sub(" ", cleaned).strip()
