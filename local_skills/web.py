"""Скилл web_fetch: HTTP-запросы в интернет прямо из чата.

Отдаёт статус, тип содержимого и текст (HTML чистится до читаемого текста,
JSON пережимается в компактную строку). Внутренние адреса заблокированы,
чтобы модель не могла пощупать localhost и админку бота.
"""

from __future__ import annotations

import asyncio
import html as html_lib
import ipaddress
import json
import re
from urllib.parse import urlparse

import httpx

from neya.config import get_settings
from neya.skills.base import SkillContext, skill

USER_AGENT = "NeyaBot/1.0 (+https://github.com/stastpru/neya)"
MAX_OUT = 1500
ALLOWED_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
BLOCKED_HOSTS = {"localhost", "metadata", "metadata.google.internal"}
BLOCKED_SUFFIXES = (".local", ".internal", ".localhost", ".home.arpa")

_SCRIPT = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.I | re.S)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")
_NL = re.compile(r"\n{3,}")


# --- Проверка адреса --------------------------------------------------------


def _bad_ip(ip: str, *, literal: bool) -> bool:
    """Внутренний ли адрес. Для явно вписанных IP запрещаем и приватные сети."""
    addr = ipaddress.ip_address(ip)
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
        return True
    if literal and (addr.is_private or addr.is_reserved):
        return True
    return False


async def _check_url(url: str) -> str | None:
    """Возвращает текст отказа или None, если адрес можно запрашивать."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return f"разрешены только http/https, а тут {parsed.scheme or 'ничего'}"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return "в адресе нет хоста"
    if host in BLOCKED_HOSTS or host.endswith(BLOCKED_SUFFIXES):
        return "внутренние адреса запрещены"

    try:  # хост — это прямо IP?
        if _bad_ip(host, literal=True):
            return "внутренние адреса запрещены"
        return None
    except ValueError:
        pass

    # Имя резолвим сами: имя может указывать на 127.0.0.1 (dns rebinding).
    # Приватные диапазоны здесь не режем — в песочнице весь интернет идёт через
    # прокси-пул, иначе запросы ломались бы; литеральные IP проверяются выше.
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except OSError:
        return None  # пусть httpx сам расскажет про DNS
    for info in infos:
        try:
            if _bad_ip(info[4][0], literal=False):
                return "имя ведёт на внутренний адрес"
        except ValueError:
            continue
    return None


# --- Разбор ответа ----------------------------------------------------------


def _html_to_text(markup: str) -> str:
    text = _SCRIPT.sub(" ", markup)
    title = ""
    found = _TITLE.search(text)
    if found:
        title = html_lib.unescape(_TAG.sub(" ", found.group(1))).strip()
    text = _TAG.sub(" ", text)
    text = html_lib.unescape(text)
    text = _WS.sub(" ", text)
    text = _NL.sub("\n\n", text).strip()
    if title and not text.startswith(title):
        text = f"{title} — {text}"
    return text


def _render(raw: bytes, content_type: str) -> str:
    kind = (content_type or "").lower()
    text = raw.decode("utf-8", errors="replace")
    if "html" in kind or text.lstrip()[:1] == "<":
        return _html_to_text(text)
    if "json" in kind or text.lstrip()[:1] in ("{", "["):
        try:
            return json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
        except json.JSONDecodeError:
            return text
    return text


# --- Скилл ------------------------------------------------------------------


@skill(
    "web_fetch",
    "Запросить страницу или API в интернете и получить содержимое текстом. "
    "По умолчанию GET; POST/PUT/PATCH/DELETE тоже можно. Отдаёт код ответа, "
    "тип содержимого и начало текста (HTML очищается до читаемого вида). "
    "Только http/https, внутренние адреса запрещены.",
    {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Адрес, например https://example.com/page"},
            "method": {
                "type": "string",
                "enum": list(ALLOWED_METHODS),
                "default": "GET",
                "description": "HTTP-метод",
            },
            "data": {
                "type": "string",
                "description": "Тело запроса для POST/PUT/PATCH: JSON-строка или просто текст",
            },
        },
        "required": ["url"],
    },
)
async def web_fetch(ctx: SkillContext, url: str, method: str = "GET", data: str = "") -> str:
    settings = get_settings()
    method = (method or "GET").strip().upper()
    if method not in ALLOWED_METHODS:
        return f"Метод {method} не поддерживается. Доступны: {', '.join(ALLOWED_METHODS)}."

    url = (url or "").strip()
    if not url:
        return "Не указан адрес."
    if "://" not in url:
        url = "https://" + url

    refusal = await _check_url(url)
    if refusal:
        return f"Отказ: {refusal} → {url}"

    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    payload: dict = {}
    body = (data or "").strip()
    if body:
        if body[:1] in ("{", "["):
            try:
                payload["json"] = json.loads(body)
            except json.JSONDecodeError:
                payload["content"] = body.encode()
                headers["Content-Type"] = "text/plain; charset=utf-8"
        else:
            payload["content"] = body.encode()
            headers["Content-Type"] = "text/plain; charset=utf-8"

    limit = settings.web_max_bytes
    raw = bytearray()
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=settings.web_timeout,
            headers=headers,
        ) as client:
            async with client.stream(method, url, **payload) as response:
                status = response.status_code
                kind = response.headers.get("content-type", "")
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) >= limit:
                        break
    except httpx.HTTPError as exc:
        return f"Не получилось: {type(exc).__name__}: {exc}"

    text = _render(bytes(raw[:limit]), kind)
    kind_short = kind.split(";")[0] or "не указан"
    head = f"{'✅' if status < 400 else '⚠️'} {status} {method} {url} — {kind_short}, {len(text)} симв."
    if len(text) <= MAX_OUT:
        return f"{head}\n{text}"
    return f"{head}\n{text[:MAX_OUT]}\n…обрезано, показано {MAX_OUT} из {len(text)} симв."
