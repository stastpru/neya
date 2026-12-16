"""Все операции с БД в одном месте — хендлеры и агент не знают про SQL."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from typing import Iterable, Sequence

from sqlalchemy import String, cast, delete, func, select, update

from neya.config import get_settings
from neya.db.base import session_scope
from neya.db.models import Chat, ChatMember, Memory, Message, Setting, Usage, User


def fingerprint(text: str, scope: str, chat_id: int | None) -> str:
    """Нормализованный отпечаток содержимого: регистр, пунктуация, пробелы не важны."""
    norm = " ".join((text or "").lower().split())
    norm = re.sub(r"[^\w\s]", "", norm)
    return hashlib.sha1(f"{scope}:{chat_id or 0}:{norm}".encode()).hexdigest()[:40]


# ---------------------------------------------------------------- users / chats
async def touch_user(user_id: int, username: str | None = None, first_name: str | None = None) -> User:
    async with session_scope() as s:
        user = await s.get(User, user_id)
        if user is None:
            user = User(id=user_id, username=username, first_name=first_name, requests_total=0)
            s.add(user)
        else:
            if username:
                user.username = username
            if first_name:
                user.first_name = first_name
            user.last_seen_at = datetime.utcnow()
        await s.flush()
        return user


async def get_user(user_id: int) -> User | None:
    async with session_scope() as s:
        return await s.get(User, user_id)


async def touch_chat(chat_id: int, title: str | None, kind: str) -> Chat:
    async with session_scope() as s:
        chat = await s.get(Chat, chat_id)
        if chat is None:
            chat = Chat(id=chat_id, title=title, kind=kind)
            s.add(chat)
        else:
            if title:
                chat.title = title
            chat.kind = kind
        await s.flush()
        return chat


async def get_chat(chat_id: int) -> Chat | None:
    async with session_scope() as s:
        return await s.get(Chat, chat_id)


async def touch_member(chat_id: int, user_id: int, nickname: str | None) -> None:
    async with session_scope() as s:
        row = (
            await s.execute(
                select(ChatMember).where(ChatMember.chat_id == chat_id, ChatMember.user_id == user_id)
            )
        ).scalar_one_or_none()
        now = datetime.utcnow()
        if row is None:
            s.add(ChatMember(chat_id=chat_id, user_id=user_id, nickname=nickname, messages=1, last_seen_at=now))
        else:
            row.messages += 1
            row.last_seen_at = now
            if nickname:
                row.nickname = nickname


async def bump_chat_messages(chat_id: int) -> None:
    async with session_scope() as s:
        await s.execute(update(Chat).where(Chat.id == chat_id).values(messages_total=Chat.messages_total + 1))


# ---------------------------------------------------------------- history
async def add_message(chat_id: int, role: str, text: str, user_id: int | None = None, name: str | None = None) -> None:
    text = (text or "").strip()
    if not text:
        return
    async with session_scope() as s:
        s.add(Message(chat_id=chat_id, user_id=user_id, role=role, text=text[:4000], name=name))


async def recent_messages(chat_id: int, limit: int) -> list[Message]:
    async with session_scope() as s:
        rows = (
            await s.execute(
                select(Message).where(Message.chat_id == chat_id).order_by(Message.id.desc()).limit(limit)
            )
        ).scalars().all()
        return list(reversed(rows))


async def count_messages(chat_id: int) -> int:
    async with session_scope() as s:
        return int(
            (await s.execute(select(func.count(Message.id)).where(Message.chat_id == chat_id))).scalar_one()
        )


async def clear_history(chat_id: int) -> None:
    async with session_scope() as s:
        await s.execute(delete(Message).where(Message.chat_id == chat_id))


# ---------------------------------------------------------------- memory
async def add_memory(
    content: str,
    *,
    scope: str = "chat",
    chat_id: int | None = None,
    user_id: int | None = None,
    kind: str = "fact",
    importance: int = 3,
) -> int:
    content = " ".join((content or "").split())[:800]
    if not content:
        return 0
    words = {w.strip(".,!?;:()[]\"'«»").lower() for w in content.split() if len(w) > 3}
    keywords = ",".join(sorted(words)[:12])
    async with session_scope() as s:
        # дедуп: та же суть в той же области (сравнение по хэшу — регистр и пунктуация не важны)
        dup = (
            await s.execute(
                select(Memory).where(
                    Memory.fingerprint == fingerprint(content, scope, chat_id if scope == "chat" else None)
                )
            )
        ).scalars().first()
        if dup is not None:
            return 0
        row = Memory(
            scope=scope,
            chat_id=chat_id if scope == "chat" else None,
            user_id=user_id,
            kind=kind,
            content=content,
            keywords=keywords,
            fingerprint=fingerprint(content, scope, chat_id if scope == "chat" else None),
            importance=max(1, min(5, int(importance))),
        )
        s.add(row)
        await s.flush()
        return row.id


async def list_memories(scope: str, chat_id: int | None = None, limit: int = 200) -> list[Memory]:
    async with session_scope() as s:
        q = select(Memory).where(Memory.scope == scope)
        if scope == "chat":
            q = q.where(Memory.chat_id == chat_id)
        q = q.order_by(Memory.importance.desc(), Memory.id.desc()).limit(limit)
        return list((await s.execute(q)).scalars().all())


async def search_memories(
    query: str, scope: str, chat_id: int | None = None, limit: int = 5
) -> list[Memory]:
    """Ключевой поиск без эмбеддингов — дёшево по токенам и без внешних вызовов."""
    tokens = {t.strip(".,!?;:()[]\"'«»").lower() for t in (query or "").split() if len(t) > 3}
    rows = await list_memories(scope, chat_id, limit=150)
    if not tokens:
        return rows[:limit]

    scored: list[tuple[float, Memory]] = []
    for row in rows:
        hay = (row.content + " " + (row.keywords or "")).lower()
        score = sum(1 for t in tokens if t in hay) + 0.15 * row.importance
        if score > 0.2:
            scored.append((score, row))
    scored.sort(key=lambda pair: (pair[0], pair[1].id), reverse=True)
    return [row for _, row in scored[:limit]]


async def bump_memory_hits(ids: Sequence[int]) -> None:
    if not ids:
        return
    async with session_scope() as s:
        await s.execute(update(Memory).where(Memory.id.in_(list(ids))).values(hits=Memory.hits + 1))


async def delete_memory(memory_id: int) -> bool:
    async with session_scope() as s:
        row = await s.get(Memory, memory_id)
        if row is None:
            return False
        await s.delete(row)
        return True


async def prune_memories(scope: str, keep: int = 400) -> None:
    """Держим память компактной: лишние — самые старые и низкоприоритетные."""
    async with session_scope() as s:
        ids = (
            await s.execute(
                select(Memory.id)
                .where(Memory.scope == scope)
                .order_by(Memory.importance.desc(), Memory.hits.desc(), Memory.id.desc())
                .offset(keep)
            )
        ).scalars().all()
        if ids:
            await s.execute(delete(Memory).where(Memory.id.in_(list(ids))))


# ---------------------------------------------------------------- usage / limits
async def get_usage(user_id: int, scope: str, day: date | None = None) -> int:
    day = day or date.today()
    async with session_scope() as s:
        row = (
            await s.execute(
                select(Usage).where(Usage.user_id == user_id, Usage.scope == scope, Usage.day == day)
            )
        ).scalar_one_or_none()
        return int(row.count) if row else 0


async def bump_usage(user_id: int, scope: str, amount: int = 1) -> int:
    day = date.today()
    async with session_scope() as s:
        row = (
            await s.execute(
                select(Usage).where(Usage.user_id == user_id, Usage.scope == scope, Usage.day == day)
            )
        ).scalar_one_or_none()
        if row is None:
            row = Usage(user_id=user_id, scope=scope, day=day, count=amount)
            s.add(row)
        else:
            row.count += amount
        await s.flush()
        return int(row.count)


async def daily_limit_for(user_id: int) -> int:
    settings = get_settings()
    async with session_scope() as s:
        user = await s.get(User, user_id)
        if user is not None and user.daily_limit is not None:
            return int(user.daily_limit)
    return settings.default_daily_limit


# ---------------------------------------------------------------- admin actions
async def set_ban(user_id: int, banned: bool, reason: str | None = None) -> User:
    async with session_scope() as s:
        user = await s.get(User, user_id)
        if user is None:
            user = User(id=user_id)
            s.add(user)
        user.is_banned = banned
        user.ban_reason = reason if banned else None
        await s.flush()
        return user


async def set_daily_limit(user_id: int, limit: int | None) -> None:
    async with session_scope() as s:
        user = await s.get(User, user_id)
        if user is None:
            user = User(id=user_id)
            s.add(user)
        user.daily_limit = limit


async def set_chat_option(chat_id: int, **values) -> bool:
    allowed = {"is_enabled", "random_reply_chance", "auto_comment_posts", "persona"}
    values = {k: v for k, v in values.items() if k in allowed}
    if not values:
        return False
    async with session_scope() as s:
        chat = await s.get(Chat, chat_id)
        if chat is None:
            return False
        for key, value in values.items():
            setattr(chat, key, value)
        return True


async def get_setting(key: str, default: str | None = None) -> str | None:
    async with session_scope() as s:
        row = await s.get(Setting, key)
        return row.value if row else default


async def set_setting(key: str, value: str) -> None:
    async with session_scope() as s:
        row = await s.get(Setting, key)
        if row is None:
            s.add(Setting(key=key, value=value))
        else:
            row.value = value


async def stats() -> dict:
    today = date.today()
    async with session_scope() as s:
        users_total = int((await s.execute(select(func.count(User.id)))).scalar_one())
        banned = int(
            (await s.execute(select(func.count(User.id)).where(User.is_banned.is_(True)))).scalar_one()
        )
        chats_total = int((await s.execute(select(func.count(Chat.id)))).scalar_one())
        groups = int(
            (await s.execute(select(func.count(Chat.id)).where(Chat.kind.in_(("group", "supergroup"))))).scalar_one()
        )
        msgs = int((await s.execute(select(func.count(Message.id)))).scalar_one())
        mem_local = int(
            (await s.execute(select(func.count(Memory.id)).where(Memory.scope == "chat"))).scalar_one()
        )
        mem_global = int(
            (await s.execute(select(func.count(Memory.id)).where(Memory.scope == "global"))).scalar_one()
        )
        today_requests = int(
            (await s.execute(select(func.coalesce(func.sum(Usage.count), 0)).where(Usage.day == today))).scalar_one()
        )
        top = (
            await s.execute(
                select(Usage.user_id, func.sum(Usage.count).label("c"))
                .where(Usage.day == today)
                .group_by(Usage.user_id)
                .order_by(func.sum(Usage.count).desc())
                .limit(10)
            )
        ).all()
    return {
        "users_total": users_total,
        "users_banned": banned,
        "chats_total": chats_total,
        "groups": groups,
        "messages": msgs,
        "memory_local": mem_local,
        "memory_global": mem_global,
        "requests_today": today_requests,
        "top_users_today": [(int(uid), int(c)) for uid, c in top],
    }


async def list_users(query: str | None = None, limit: int = 50) -> list[dict]:
    async with session_scope() as s:
        q = select(User).order_by(User.last_seen_at.desc()).limit(limit)
        if query:
            q = q.where(
                (User.username.ilike(f"%{query}%"))
                | (cast(User.id, String).ilike(f"%{query}%"))
                | (User.first_name.ilike(f"%{query}%"))
            )
        rows = (await s.execute(q)).scalars().all()
        return [
            {
                "id": u.id,
                "username": u.username,
                "first_name": u.first_name,
                "is_banned": u.is_banned,
                "daily_limit": u.daily_limit,
                "requests_total": u.requests_total,
                "last_seen_at": u.last_seen_at,
            }
            for u in rows
        ]


async def list_chats(limit: int = 50) -> list[dict]:
    async with session_scope() as s:
        rows = (
            await s.execute(select(Chat).order_by(Chat.messages_total.desc()).limit(limit))
        ).scalars().all()
        return [
            {
                "id": c.id,
                "title": c.title,
                "kind": c.kind,
                "is_enabled": c.is_enabled,
                "messages_total": c.messages_total,
                "random_reply_chance": c.random_reply_chance,
            }
            for c in rows
        ]
