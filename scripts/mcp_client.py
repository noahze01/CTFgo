"""通用 MCP 客户端：把 MCP tool/resource 包装成同步调用。

平台只提供 MCP（没有 REST/curl API）时，workspace 的 adapter 可以用它实现
BaseAdapter 的 list/detail/submit/target 方法；上层 poll/ingest/cycle 不变。

支持：
- Streamable HTTP: transport: streamable-http, url: ...
- stdio: transport: stdio, command: ..., args: [...]
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Callable

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamablehttp_client
from pydantic import AnyUrl


class MCPError(RuntimeError):
    pass


class MCPClient:
    def __init__(self, cfg: dict[str, Any], base_dir: str | Path | None = None):
        self.cfg = cfg or {}
        self.base_dir = Path(base_dir or ".").resolve()
        self.transport = str(self.cfg.get("transport") or "streamable-http").lower()

    # ---------- config ----------

    def _read_json_file(self, rel: str | None) -> dict[str, Any]:
        if not rel:
            return {}
        p = Path(rel)
        if not p.is_absolute():
            p = self.base_dir / p
        if not p.exists():
            raise MCPError(f"MCP 配置文件不存在: {p}")
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise MCPError(f"MCP 配置文件必须是 JSON object: {p}")
        return data

    def _headers(self) -> dict[str, str] | None:
        inline = self.cfg.get("headers") or {}
        headers = {str(k): str(v) for k, v in inline.items()}
        headers.update({str(k): str(v) for k, v in self._read_json_file(self.cfg.get("headers_file")).items()})
        return headers or None

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in self._read_json_file(self.cfg.get("env_file")).items()})
        return env

    def _timeout(self, key: str, default: float) -> float:
        return float(self.cfg.get(key, default))

    # ---------- transport ----------

    def _stream(self):
        if self.transport in ("streamable-http", "streamable_http", "http"):
            url = self.cfg.get("url")
            if not url:
                raise MCPError("MCP transport=streamable-http 但缺少 url")
            return streamablehttp_client(
                str(url),
                headers=self._headers(),
                timeout=self._timeout("timeout", 30.0),
                sse_read_timeout=self._timeout("sse_read_timeout", 300.0),
            )
        if self.transport == "stdio":
            command = self.cfg.get("command")
            args = list(self.cfg.get("args") or [])
            if isinstance(command, list):
                command, *extra = command
                args = [*extra, *args]
            if not command:
                raise MCPError("MCP transport=stdio 但缺少 command")
            cwd = self.cfg.get("cwd")
            if cwd and not Path(cwd).is_absolute():
                cwd = str(self.base_dir / cwd)
            params = StdioServerParameters(
                command=str(command),
                args=[str(x) for x in args],
                env=self._env(),
                cwd=cwd,
            )
            return stdio_client(params)
        raise MCPError(f"不支持的 MCP transport: {self.transport}")

    async def _run(self, action: Callable[[ClientSession], Any]) -> Any:
        async with self._stream() as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await action(session)

    # ---------- public sync API ----------

    def list_tools(self) -> list[dict[str, Any]]:
        async def action(session: ClientSession):
            result = await session.list_tools()
            return [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": getattr(tool, "inputSchema", None),
                }
                for tool in result.tools
            ]

        return asyncio.run(self._run(action))

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        async def action(session: ClientSession):
            return await session.call_tool(name, arguments or {})

        result = asyncio.run(self._run(action))
        return self._parse_tool_result(result)

    def read_resource(self, uri: str) -> Any:
        async def action(session: ClientSession):
            return await session.read_resource(AnyUrl(uri))

        result = asyncio.run(self._run(action))
        return self._parse_resource_result(result)

    # ---------- result parsing ----------

    def _parse_tool_result(self, result: Any) -> Any:
        structured = getattr(result, "structuredContent", None)
        if structured is None:
            structured = getattr(result, "structured_content", None)
        parts: list[Any] = []
        for item in getattr(result, "content", None) or []:
            text = getattr(item, "text", None)
            if text is not None:
                parts.append(self._maybe_json(text))
                continue
            resource = getattr(item, "resource", None)
            if resource is not None:
                if getattr(resource, "text", None) is not None:
                    parts.append(self._maybe_json(resource.text))
                elif getattr(resource, "blob", None) is not None:
                    parts.append(resource.blob)
        if getattr(result, "isError", False):
            raise MCPError(f"MCP tool error: {structured if structured is not None else parts}")
        if structured is not None:
            return structured
        if len(parts) == 1:
            return parts[0]
        if parts:
            return {"content": parts}
        return {}

    def _parse_resource_result(self, result: Any) -> Any:
        parts: list[Any] = []
        for item in getattr(result, "contents", None) or []:
            if getattr(item, "text", None) is not None:
                parts.append(self._maybe_json(item.text))
            elif getattr(item, "blob", None) is not None:
                parts.append(item.blob)
        if len(parts) == 1:
            return parts[0]
        return {"contents": parts}

    @staticmethod
    def _maybe_json(text: str) -> Any:
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            return text
