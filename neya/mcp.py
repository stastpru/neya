"""Минимальный MCP-клиент (stdio, JSON-RPC 2.0).

Конфиг mcp.json:
{
  "servers": {
    "fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]}
  }
}

Каждый tool сервера регистрируется как скилл `mcp_<server>_<tool>`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

from neya.skills.base import Skill, SkillContext, registry

log = logging.getLogger(__name__)
CONFIG_PATH = Path("mcp.json")


class MCPClient:
    def __init__(self, name: str, command: str, args: list[str] | None = None, env: dict | None = None) -> None:
        self.name = name
        self.command = command
        self.args = args or []
        self.env = {**os.environ, **(env or {})}
        self.proc: asyncio.subprocess.Process | None = None
        self._next_id = 0
        self._lock = asyncio.Lock()
        self.tools: list[dict] = []

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            self.command,
            *self.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=self.env,
            limit=4 * 1024 * 1024,
        )
        await self._request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "neya", "version": "1.0.0"},
            },
        )
        await self._notify("notifications/initialized", {})
        result = await self._request("tools/list", {})
        self.tools = result.get("tools", []) if isinstance(result, dict) else []
        log.info("MCP %s: %d инструментов", self.name, len(self.tools))

    async def _send(self, payload: dict) -> None:
        if not self.proc or self.proc.stdin is None:
            raise RuntimeError("MCP-процесс не запущен")
        self.proc.stdin.write((json.dumps(payload) + "\n").encode())
        await self.proc.stdin.drain()

    async def _notify(self, method: str, params: dict) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def _request(self, method: str, params: dict, timeout: float = 30.0) -> dict:
        async with self._lock:
            self._next_id += 1
            req_id = self._next_id
            await self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            deadline = asyncio.get_event_loop().time() + timeout
            while True:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0 or self.proc is None or self.proc.stdout is None:
                    raise TimeoutError(f"MCP {self.name}: таймаут {method}")
                line = await asyncio.wait_for(self.proc.stdout.readline(), timeout=remaining)
                if not line:
                    raise RuntimeError(f"MCP {self.name}: процесс завершился")
                try:
                    message = json.loads(line.decode())
                except json.JSONDecodeError:
                    continue
                if message.get("id") != req_id:
                    continue  # серверные нотификации игнорируем
                if "error" in message:
                    raise RuntimeError(f"MCP {self.name}: {message['error']}")
                return message.get("result", {})

    async def call_tool(self, tool: str, arguments: dict) -> str:
        result = await self._request("tools/call", {"name": tool, "arguments": arguments}, timeout=60)
        content = result.get("content") if isinstance(result, dict) else None
        if isinstance(content, list):
            chunks = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
            return "\n".join(chunks)[:4000] or json.dumps(result)[:2000]
        return json.dumps(result, ensure_ascii=False)[:2000]

    async def stop(self) -> None:
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), timeout=5)
            except Exception:  # noqa: BLE001
                self.proc.kill()


_clients: dict[str, MCPClient] = {}


async def init_mcp(path: Path = CONFIG_PATH) -> int:
    if not path.exists():
        return 0
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        log.warning("mcp.json не прочитан: %s", exc)
        return 0

    count = 0
    for server_name, spec in (config.get("servers") or {}).items():
        command = spec.get("command")
        if not command:
            continue
        client = MCPClient(server_name, command, spec.get("args"), spec.get("env"))
        try:
            await client.start()
        except Exception as exc:  # noqa: BLE001
            log.warning("MCP %s не стартовал: %s", server_name, exc)
            await client.stop()
            continue
        _clients[server_name] = client
        for tool in client.tools:
            _register_tool(client, tool)
            count += 1
    log.info("MCP: подключено серверов %d, скиллов %d", len(_clients), count)
    return count


def _register_tool(client: MCPClient, tool: dict) -> None:
    tool_name = tool.get("name", "")
    if not tool_name:
        return
    skill_name = f"mcp_{client.name}_{tool_name}"[:64]

    async def handler(ctx: SkillContext, _client: MCPClient = client, _tool: str = tool_name, **kwargs) -> str:
        return await _client.call_tool(_tool, kwargs)

    registry.add(
        Skill(
            name=skill_name,
            description=tool.get("description") or f"MCP tool {tool_name} ({client.name})",
            parameters=tool.get("inputSchema") or {"type": "object", "properties": {}},
            func=handler,
            source="mcp",
        )
    )


async def shutdown_mcp() -> None:
    for client in list(_clients.values()):
        await client.stop()
    _clients.clear()


def has_mcp() -> bool:
    return bool(_clients)
