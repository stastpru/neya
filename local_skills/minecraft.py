"""Пинг Minecraft-серверов ThreadCraft по протоколу Server List Ping (1.7+).

Без сторонних библиотек: только asyncio + struct.
Возвращает онлайн, версию, MOTD и реальный пинг в миллисекундах.
"""

from __future__ import annotations

import asyncio
import json
import re
import struct
import time
from dataclasses import dataclass

from neya.skills.base import SkillContext, skill

MAIN = ("threadcraft.mristr.fun", 25565)

PROTOCOL_VERSION = 765  # 1.20.4; для status-запроса версия почти не влияет
# Прокси перед ThreadCraft отвечает только на "любую версию" (-1), поэтому пробуем по очереди
PROTOCOL_ATTEMPTS = (-1, 765)
TIMEOUT = 6.0
# Общий бюджет на один сервер: сервер отвечает нестабильно (холодный старт),
# но бот не должен висеть дольше этого.
BUDGET = 14.0
MAX_PACKET = 1 << 21

_SECTION_CODE = re.compile(r"§.")


# --- Вары и строки протокола ------------------------------------------------


def _varint(value: int) -> bytes:
    """VarInt с поддержкой отрицательных значений (для protocol version)."""
    if value < 0:
        value += 1 << 32
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _pack_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    return _varint(len(raw)) + raw


class _Cursor:
    """Чтение VarInt/String из уже полученного пакета."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def varint(self) -> int:
        num = 0
        shift = 0
        while True:
            if self.pos >= len(self.data):
                raise ValueError("обрезанный VarInt")
            byte = self.data[self.pos]
            self.pos += 1
            num |= (byte & 0x7F) << shift
            if not byte & 0x80:
                if num >= 1 << 31:
                    num -= 1 << 32
                return num
            shift += 7
            if shift > 35:
                raise ValueError("VarInt слишком длинный")

    def string(self) -> str:
        length = self.varint()
        if length < 0 or self.pos + length > len(self.data):
            raise ValueError("битая строка в пакете")
        raw = self.data[self.pos : self.pos + length]
        self.pos += length
        return raw.decode("utf-8", errors="replace")


async def _read_varint(reader: asyncio.StreamReader) -> int:
    num = 0
    shift = 0
    while True:
        byte = (await reader.readexactly(1))[0]
        num |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return num - (1 << 32) if num >= 1 << 31 else num
        shift += 7
        if shift > 35:
            raise ValueError("VarInt слишком длинный")


# --- Разбор ответа ----------------------------------------------------------


@dataclass
class Status:
    ok: bool
    host: str
    port: int
    online: int = 0
    maximum: int = 0
    version: str = ""
    motd: str = ""
    sample: list[str] | None = None
    latency_ms: int | None = None
    error: str = ""


def _flatten(component) -> str:
    """MOTD в 1.7+ — строка или JSON-компонент. Достаём плоский текст."""
    if component is None:
        return ""
    if isinstance(component, str):
        return component
    if isinstance(component, list):
        return "".join(_flatten(part) for part in component)
    if isinstance(component, dict):
        text = _flatten(component.get("text"))
        extra = component.get("extra")
        if extra:
            text += _flatten(extra)
        return text
    return str(component)


def _clean_motd(raw) -> str:
    text = _SECTION_CODE.sub("", _flatten(raw))
    text = " ".join(text.split())
    return text[:200]


async def _ping_once(
    host: str, port: int, protocol: int, timeout: float
) -> Status:
    """Один SLP-запрос: handshake → status → ping/pong."""
    status = Status(ok=False, host=host, port=port)
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=timeout
        )
    except (asyncio.TimeoutError, TimeoutError):
        status.error = f"таймаут {timeout:g} с (сервер не ответил на подключение)"
        return status
    except OSError as exc:
        status.error = f"не удалось подключиться: {exc}"
        return status

    try:
        handshake = (
            _varint(0x00)
            + _varint(protocol)
            + _pack_string(host)
            + struct.pack(">H", port)
            + _varint(1)  # next state: status
        )
        writer.write(_varint(len(handshake)) + handshake)
        writer.write(_varint(1) + _varint(0x00))  # status request
        await writer.drain()

        length = await asyncio.wait_for(_read_varint(reader), timeout=timeout)
        if length <= 0 or length > MAX_PACKET:
            raise ValueError(f"некорректная длина пакета: {length}")
        payload = await asyncio.wait_for(reader.readexactly(length), timeout=timeout)

        cursor = _Cursor(payload)
        packet_id = cursor.varint()
        if packet_id != 0x00:
            raise ValueError(f"неожиданный пакет 0x{packet_id:02x}")
        data = json.loads(cursor.string())

        status.ok = True
        status.version = _clean_motd((data.get("version") or {}).get("name")) or "?"
        status.motd = _clean_motd((data.get("description") or {}))
        players = data.get("players") or {}
        status.online = int(players.get("online") or 0)
        status.maximum = int(players.get("max") or 0)
        sample = players.get("sample") or []
        names = [
            str((item or {}).get("name", "")).strip()
            for item in sample
            if isinstance(item, dict)
        ]
        status.sample = [name for name in names if name][:5]

        # ping/pong — честная задержка
        stamp = int(time.time() * 1000)
        ping_packet = _varint(0x01) + struct.pack(">q", stamp)
        started = time.perf_counter()
        writer.write(_varint(len(ping_packet)) + ping_packet)
        await writer.drain()
        pong_len = await asyncio.wait_for(_read_varint(reader), timeout=timeout)
        if pong_len > 0:
            await asyncio.wait_for(reader.readexactly(pong_len), timeout=timeout)
            status.latency_ms = int((time.perf_counter() - started) * 1000)

        return status
    except (asyncio.TimeoutError, TimeoutError):
        status.ok = False
        status.error = f"сервер не ответил за {timeout:g} с"
        return status
    except Exception as exc:  # noqa: BLE001
        status.ok = False
        status.error = f"ошибка протокола: {exc}"
        return status
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass


async def _ping(host: str, port: int, timeout: float = TIMEOUT) -> Status:
    """Пробуем разные protocol version: прокси ThreadCraft отвечает не на все.

    Всё ограничено общим бюджетом BUDGET секунд, чтобы бот не висел.
    """
    loop = asyncio.get_event_loop()
    deadline = loop.time() + BUDGET
    last: Status | None = None

    while True:
        round_failed_connect = False
        for protocol in PROTOCOL_ATTEMPTS:
            remaining = deadline - loop.time()
            if remaining < 0.5:
                break
            try:
                status = await asyncio.wait_for(
                    _ping_once(host, port, protocol, min(timeout, remaining)),
                    timeout=min(timeout, remaining),
                )
            except (asyncio.TimeoutError, TimeoutError):
                status = Status(
                    ok=False, host=host, port=port, error=f"сервер не ответил за {timeout:g} с"
                )
            if status.ok:
                return status
            last = status
            # явный отказ в подключении — дальше пробовать бессмысленно
            if "не удалось подключиться" in status.error:
                round_failed_connect = True
                break

        if round_failed_connect or loop.time() >= deadline:
            break
        await asyncio.sleep(0.3)  # сервер мог просто «просыпаться»

    return last or Status(ok=False, host=host, port=port, error="нет попыток")


def _format(status: Status, label: str) -> str:
    address = f"{status.host}:{status.port}"
    if not status.ok:
        return f"❌ {label} ({address}) — офлайн: {status.error}"

    lines = [f"✅ {label} ({address}) — онлайн"]
    if status.maximum:
        lines.append(f"игроков: {status.online}/{status.maximum}")
    else:
        lines.append(f"игроков: {status.online}")
    if status.version:
        lines.append(f"версия: {status.version}")
    if status.latency_ms is not None:
        lines.append(f"пинг: {status.latency_ms} мс")
    if status.motd:
        lines.append(f"MOTD: {status.motd}")
    if status.sample:
        lines.append("в списке: " + ", ".join(status.sample))
    return "\n".join(" • " + line if index else line for index, line in enumerate(lines))


@skill(
    "minecraft_status",
    "Проверить, работает ли Minecraft-сервер ThreadCraft (threadcraft.mristr.fun:25565): "
    "онлайн, число игроков, версия, MOTD, пинг.",
    {"type": "object", "properties": {}},
)
async def minecraft_status_skill(ctx: SkillContext) -> str:
    host, port = MAIN
    return _format(await _ping(host, port), "ThreadCraft")
