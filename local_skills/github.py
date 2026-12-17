"""Скилл github_api: запросы к GitHub REST API.

Только чтение (GET): репозитории, issue, pull request, релизы, поиск, код.
Токен берётся из GITHUB_TOKEN (.env) — без него лимит 60 запросов в час.
Ответ пережимается в компактный JSON: полные URL-простыни модели не нужны.
"""

from __future__ import annotations

import json

import httpx

from neya.config import get_settings
from neya.skills.base import SkillContext, skill

MAX_OUT = 1500
# Поля, которые реально нужны, чтобы ответить человеку. Остальное — мусор для модели.
KEEP = {
    "full_name", "name", "path", "description", "html_url", "language", "private",
    "stargazers_count", "forks_count", "watchers_count", "open_issues_count",
    "default_branch", "archived", "state", "number", "title", "body", "login",
    "total_count", "sha", "tag_name", "draft", "prerelease", "created_at",
    "updated_at", "published_at", "pushed_at", "merged", "message",
    "documentation_url", "type", "size", "pinned",
}
TEXT_LIMIT = 220  # длинные body/title режем


def _trim(value: str) -> str:
    value = " ".join(str(value).split())
    return value if len(value) <= TEXT_LIMIT else value[:TEXT_LIMIT] + "…"


def _pick(obj, depth: int = 0, keep: int = 8):
    """Оставляет только содержательные поля, чтобы ответ влез в лимит."""
    if depth > 3:
        return "…"
    if isinstance(obj, dict):
        out: dict = {}
        for key, value in obj.items():
            if key in KEEP:
                out[key] = _trim(value) if isinstance(value, str) else _pick(value, depth + 1, keep)
            elif key == "items" and isinstance(value, list):
                out["items"] = [_pick(item, depth + 1, keep) for item in value[:keep]]
        if out:
            return out
        # незнакомая структура — покажем верхние ключи, чтобы было видно, что пришло
        return {
            key: _trim(value) if isinstance(value, str) else _pick(value, depth + 1, keep)
            for key, value in list(obj.items())[:5]
        }
    if isinstance(obj, list):
        return [_pick(item, depth + 1, keep) for item in obj[:keep]]
    if isinstance(obj, str):
        return _trim(obj)
    return obj


def _fit(payload) -> str:
    """Сжимаем JSON до лимита, уменьшая число элементов, а не режа строку посередине."""
    text = ""
    for keep in (8, 4, 2, 1):
        text = json.dumps(_pick(payload, keep=keep), ensure_ascii=False, separators=(",", ":"))
        if len(text) <= MAX_OUT:
            return text
    return text[:MAX_OUT] + f"\n…обрезано ({len(text)} симв.)"


def _clean_path(path: str) -> str:
    path = (path or "").strip()
    for prefix in ("https://api.github.com/", "http://api.github.com/", "api.github.com/"):
        if path.lower().startswith(prefix):
            path = path[len(prefix) :]
    return path.lstrip("/")


@skill(
    "github_api",
    "Запрос к GitHub REST API, только чтение. path — путь после api.github.com, "
    "можно с query: 'repos/octocat/Hello-World', 'repos/o/r/issues?state=open', "
    "'search/repositories?q=telegram+bot&sort=stars', 'repos/o/r/releases', "
    "'search/code?q=repo:o/r+filename:bot.py', 'users/octocat'. "
    "Отдаёт компактный JSON и остаток лимита запросов.",
    {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Путь API, например repos/torvalds/linux или search/repositories?q=aiogram",
            },
        },
        "required": ["path"],
    },
)
async def github_api(ctx: SkillContext, path: str) -> str:
    settings = get_settings()
    path = _clean_path(path)
    if not path:
        return "Нужен путь, например repos/torvalds/linux."

    url = f"{settings.github_api_base.rstrip('/')}/{path}"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "NeyaBot/1.0",
    }
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"

    try:
        async with httpx.AsyncClient(timeout=settings.web_timeout, follow_redirects=True) as client:
            response = await client.get(url, headers=headers)
            remaining = response.headers.get("x-ratelimit-remaining", "?")
            payload = response.json() if response.content else {}
    except httpx.HTTPError as exc:
        return f"GitHub не ответил: {type(exc).__name__}: {exc}"
    except ValueError:
        return "GitHub ответил не JSON — похоже, путь неверный."

    mark = "✅" if response.status_code < 400 else "⚠️"
    head = f"{mark} {response.status_code} GET /{path} · лимит остался: {remaining}"
    if not settings.github_token:
        head += " (без токена)"

    if isinstance(payload, dict) and payload.get("message") and response.status_code >= 400:
        return f"{head}\n{payload['message']}"

    text = _fit(payload)
    return f"{head}\n{text}"
