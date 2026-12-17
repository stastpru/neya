"""Оффлайн-проверка скилла minecraft: фейковый SLP-сервер на localhost."""

from __future__ import annotations

import asyncio
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DB_URL", "sqlite+aiosqlite:////tmp/neya_mc.db")
os.environ.setdefault("BOT_TOKEN", "1:T")
os.environ.setdefault("LLM_API_KEY", "x")

from neya.skills import load_file_skills  # noqa: E402
from neya.skills.base import registry  # noqa: E402


async def _read_varint(reader) -> int:
    num = 0
    shift = 0
    while True:
        byte = (await reader.readexactly(1))[0]
        num |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return num
        shift += 7


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _string(text: str) -> bytes:
    raw = text.encode()
    return _varint(len(raw)) + raw


STATUS = {
    "version": {"name": "Paper 1.21.4", "protocol": 769},
    "players": {
        "online": 37,
        "max": 200,
        "sample": [{"name": "Steve"}, {"name": "Alex"}],
    },
    "description": {"text": "§6ThreadCraft§r — выживание\n§7Ванильное, без лагов"},
}


async def handle(reader, writer) -> None:
    try:
        # handshake
        length = await _read_varint(reader)
        body = await reader.readexactly(length)
        pos = 0
        # packet id
        pid = body[pos]
        pos += 1
        assert pid == 0x00, pid
        # protocol varint
        while body[pos] & 0x80:
            pos += 1
        pos += 1
        host_len = body[pos]
        host = body[pos + 1 : pos + 1 + host_len].decode()
        pos += 1 + host_len
        port = struct.unpack(">H", body[pos : pos + 2])[0]
        print(f"  сервер получил handshake: host={host} port={port}")

        # status request
        await _read_varint(reader)
        await reader.readexactly(1)

        payload = _varint(0x00) + _string(json.dumps(STATUS))
        writer.write(_varint(len(payload)) + payload)
        await writer.drain()

        # ping → pong
        pong_len = await _read_varint(reader)
        pong = await reader.readexactly(pong_len)
        writer.write(_varint(len(pong)) + pong)
        await writer.drain()
    except Exception as exc:  # noqa: BLE001
        print("  фейковый сервер: ", type(exc).__name__, exc)
    finally:
        writer.close()


async def main() -> None:
    load_file_skills("local_skills")
    names = registry.names()
    print("скиллы:", [n for n in names if "minecraft" in n])
    skill_mod = sys.modules["neya_local_skill_minecraft"]
    print("схема:", json.dumps(registry.get("minecraft_status").parameters, ensure_ascii=False))

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    print(f"\nфейковый сервер на 127.0.0.1:{port}")

    status = await skill_mod._ping("127.0.0.1", port, timeout=5)
    print("\n" + skill_mod._format(status, "ThreadCraft (тест)"))
    assert status.ok, status.error
    assert status.online == 37 and status.maximum == 200, (status.online, status.maximum)
    assert status.version == "Paper 1.21.4", status.version
    assert "ThreadCraft" in status.motd and "§" not in status.motd, status.motd
    assert status.latency_ms is not None
    assert status.sample == ["Steve", "Alex"], status.sample

    # закрытый порт → внятная ошибка, а не исключение
    server.close()
    await server.wait_closed()
    dead = await skill_mod._ping("127.0.0.1", port, timeout=2)
    print("\n" + skill_mod._format(dead, "ThreadCraft (закрыт)"))
    assert not dead.ok and dead.error

    # скилл без параметров и без сети не должен падать
    from neya.skills.base import SkillContext

    ctx = SkillContext(chat_id=1, user_id=2)
    print("\n(сеть недоступна) " + await registry.call("minecraft_status", ctx, {}))
    print("\n🎉 скилл minecraft проверен")


asyncio.run(main())
