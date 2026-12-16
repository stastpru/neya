"""Веб-админка Неи: статистика, баны, лимиты, настройки чатов.

Минимально, без внешних зависимостей: aiohttp + server-rendered HTML + Basic Auth.
"""

from __future__ import annotations

import base64
import hmac
import logging
from html import escape
from typing import Callable

from aiohttp import web

from neya.config import get_settings
from neya.db import repo
from neya.llm import get_llm

log = logging.getLogger(__name__)


def _check_auth(request: web.Request) -> bool:
    settings = get_settings()
    header = request.headers.get("Authorization", "")
    if not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:]).decode()
        login, _, password = decoded.partition(":")
    except Exception:  # noqa: BLE001
        return False
    return hmac.compare_digest(login, settings.admin_login) and hmac.compare_digest(
        password, settings.admin_password
    )


def basic_auth(handler: Callable) -> Callable:
    async def wrapper(request: web.Request) -> web.StreamResponse:
        if not _check_auth(request):
            return web.Response(
                status=401,
                text="Требуется авторизация",
                headers={"WWW-Authenticate": 'Basic realm="neya-admin"'},
            )
        return await handler(request)

    return wrapper


def _layout(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · Нея</title>
<style>
  :root {{ --bg:#0f1116; --card:#181b23; --line:#262b36; --txt:#e8eaf0; --dim:#9aa3b2; --acc:#7c9cff; --bad:#ff6b6b; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:24px; background:var(--bg); color:var(--txt);
         font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }}
  h1 {{ font-size:22px; margin:0 0 4px; }} h2 {{ font-size:16px; margin:28px 0 10px; color:var(--acc); }}
  .sub {{ color:var(--dim); font-size:13px; margin-bottom:20px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }}
  .card .n {{ font-size:24px; font-weight:600; }} .card .l {{ color:var(--dim); font-size:12px; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border-radius:12px; overflow:hidden; }}
  th,td {{ padding:10px 12px; text-align:left; font-size:13px; border-bottom:1px solid var(--line); vertical-align:middle; }}
  th {{ color:var(--dim); font-weight:500; background:#14171e; }}
  tr:last-child td {{ border-bottom:none; }}
  .pill {{ padding:2px 8px; border-radius:999px; font-size:11px; background:#243049; color:#a8c1ff; }}
  .pill.bad {{ background:#3a1f26; color:#ff9d9d; }}
  input,button {{ font:inherit; font-size:13px; border-radius:8px; border:1px solid var(--line);
                 background:#11141b; color:var(--txt); padding:6px 9px; }}
  input[type=number] {{ width:80px; }}
  button {{ cursor:pointer; background:#22305a; border-color:#2f3f70; }}
  button:hover {{ background:#2b3c6d; }} button.danger {{ background:#4a1f26; border-color:#6a2b33; }}
  .row {{ display:flex; gap:6px; align-items:center; flex-wrap:wrap; }}
  form.inline {{ display:contents; }}
  .muted {{ color:var(--dim); }} a {{ color:var(--acc); }}
  .empty {{ padding:18px; color:var(--dim); background:var(--card); border-radius:12px; }}
</style></head><body>
<h1>Нея · админка</h1>
<div class="sub">{escape(title)}</div>
{body}
</body></html>"""


@basic_auth
async def dashboard(request: web.Request) -> web.Response:
    query = request.query.get("q", "").strip()
    stats = await repo.stats()
    users = await repo.list_users(query or None, limit=50)
    chats = await repo.list_chats(limit=30)
    llm = get_llm().usage_summary

    cards = [
        ("Юзеров", stats["users_total"]),
        ("В бане", stats["users_banned"]),
        ("Чатов", stats["chats_total"]),
        ("Групп", stats["groups"]),
        ("Сообщений", stats["messages"]),
        ("Память чатов", stats["memory_local"]),
        ("Память общая", stats["memory_global"]),
        ("Запросов сегодня", stats["requests_today"]),
        ("Токенов (сессия)", f"{llm['prompt_tokens']}→{llm['completion_tokens']}"),
    ]
    cards_html = "".join(
        f'<div class="card"><div class="n">{escape(str(value))}</div><div class="l">{escape(label)}</div></div>'
        for label, value in cards
    )

    top_users = stats["top_users_today"]
    if top_users:
        top_html = "<div class='row'>" + "".join(
            f"<span class='pill'>{uid}: {count}</span>" for uid, count in top_users
        ) + "</div>"
    else:
        top_html = "<div class='empty'>пока пусто</div>"

    rows = []
    for user in users:
        uid = user["id"]
        badge = "<span class='pill bad'>бан</span>" if user["is_banned"] else "<span class='pill'>ок</span>"
        limit_value = "" if user["daily_limit"] is None else user["daily_limit"]
        rows.append(
            f"<tr><td>{uid}</td>"
            f"<td>{escape(user['first_name'] or '—')}<br><span class='muted'>@{escape(user['username'] or '—')}</span></td>"
            f"<td>{badge}</td>"
            f"<td>{user['requests_total']}</td>"
            f"<td><form method='post' action='/action/limit' class='row'>"
            f"<input type='hidden' name='user_id' value='{uid}'>"
            f"<input type='number' name='limit' value='{limit_value}' placeholder='20' min='0'>"
            f"<button>save</button></form></td>"
            f"<td><div class='row'>"
            f"<form method='post' action='/action/{'unban' if user['is_banned'] else 'ban'}'>"
            f"<input type='hidden' name='user_id' value='{uid}'>"
            f"<button class='{'danger' if not user['is_banned'] else ''}'>"
            f"{'разбан' if user['is_banned'] else 'бан'}</button></form></div></td></tr>"
        )
    users_html = (
        "<table><thead><tr><th>id</th><th>имя</th><th>статус</th><th>запросов всего</th>"
        "<th>лимит/сутки</th><th></th></tr></thead><tbody>"
        + ("".join(rows) or "<tr><td colspan='6' class='muted'>юзеров пока нет</td></tr>")
        + "</tbody></table>"
    )

    chat_rows = []
    for chat in chats:
        cid = chat["id"]
        chance = "" if chat["random_reply_chance"] is None else chat["random_reply_chance"]
        chat_rows.append(
            f"<tr><td>{cid}</td><td>{escape(chat['title'] or '—')}<br>"
            f"<span class='muted'>{escape(chat['kind'])}</span></td>"
            f"<td>{chat['messages_total']}</td>"
            f"<td><form method='post' action='/action/chat' class='row'>"
            f"<input type='hidden' name='chat_id' value='{cid}'>"
            f"<input type='number' step='0.01' min='0' max='1' name='chance' value='{chance}' "
            f"placeholder='0.03'>"
            f"<label class='muted'><input type='checkbox' name='auto' value='1' "
            f"{'checked' if chat['is_enabled'] else ''}> вкл</label>"
            f"<button>save</button></form></td></tr>"
        )
    chats_html = (
        "<table><thead><tr><th>id</th><th>чат</th><th>сообщений</th><th>шанс случайного ответа</th>"
        "</tr></thead><tbody>"
        + ("".join(chat_rows) or "<tr><td colspan='4' class='muted'>чатов пока нет</td></tr>")
        + "</tbody></table>"
    )

    body = (
        f"<div class='grid'>{cards_html}</div>"
        f"<h2>Топ пользователей сегодня</h2>{top_html}"
        f"<h2>Пользователи</h2>"
        f"<form method='get' action='/' class='row' style='margin-bottom:10px'>"
        f"<input name='q' placeholder='id, @username или имя' value='{escape(query)}'>"
        f"<button>найти</button></form>{users_html}"
        f"<h2>Чаты</h2>{chats_html}"
        "<p class='muted' style='margin-top:24px'>Лимит: пусто = по умолчанию "
        f"({get_settings().default_daily_limit}/сутки), 0 = безлимит.</p>"
    )
    return web.Response(text=_layout("статистика и управление", body), content_type="text/html")


@basic_auth
async def action_ban(request: web.Request) -> web.Response:
    data = await request.post()
    try:
        user_id = int(str(data.get("user_id", "")))
    except ValueError:
        raise web.HTTPBadRequest(text="bad user_id")
    await repo.touch_user(user_id)
    await repo.set_ban(user_id, True, str(data.get("reason") or "решение администратора"))
    raise web.HTTPFound("/")


@basic_auth
async def action_unban(request: web.Request) -> web.Response:
    data = await request.post()
    try:
        user_id = int(str(data.get("user_id", "")))
    except ValueError:
        raise web.HTTPBadRequest(text="bad user_id")
    await repo.set_ban(user_id, False)
    raise web.HTTPFound("/")


@basic_auth
async def action_limit(request: web.Request) -> web.Response:
    data = await request.post()
    try:
        user_id = int(str(data.get("user_id", "")))
    except ValueError:
        raise web.HTTPBadRequest(text="bad user_id")
    raw = str(data.get("limit", "")).strip()
    limit: int | None
    if raw == "":
        limit = None
    else:
        try:
            limit = int(raw)
        except ValueError:
            raise web.HTTPBadRequest(text="bad limit")
        if limit <= 0:
            limit = 0  # 0 = безлимит в нашей логике (>= 0 всегда разрешает)
    await repo.set_daily_limit(user_id, limit)
    raise web.HTTPFound("/")


@basic_auth
async def action_chat(request: web.Request) -> web.Response:
    data = await request.post()
    try:
        chat_id = int(str(data.get("chat_id", "")))
    except ValueError:
        raise web.HTTPBadRequest(text="bad chat_id")
    values: dict = {"is_enabled": bool(data.get("auto"))}
    raw = str(data.get("chance", "")).strip()
    if raw:
        try:
            values["random_reply_chance"] = max(0.0, min(1.0, float(raw)))
        except ValueError:
            pass
    await repo.set_chat_option(chat_id, **values)
    raise web.HTTPFound("/")


@basic_auth
async def api_stats(request: web.Request) -> web.Response:
    return web.json_response(await repo.stats())


def create_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/", dashboard)
    app.router.add_get("/api/stats", api_stats)
    app.router.add_post("/action/ban", action_ban)
    app.router.add_post("/action/unban", action_unban)
    app.router.add_post("/action/limit", action_limit)
    app.router.add_post("/action/chat", action_chat)
    return app


async def start_admin_server() -> web.AppRunner:
    settings = get_settings()
    runner = web.AppRunner(create_app())
    await runner.setup()
    site = web.TCPSite(runner, settings.admin_host, settings.admin_port)
    await site.start()
    log.info("админка: http://%s:%s/", settings.admin_host, settings.admin_port)
    return runner
