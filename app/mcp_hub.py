"""Keeps live MCP client sessions for the dashboard.

Why a background loop: MCP sessions are async and stateful (some servers, e.g. a broker's
hosted server, remember the login against the session). FastAPI request handlers are short
lived, so one daemon thread runs an asyncio loop that owns the sessions; handlers submit
work to it and wait.

Safety: `call_tool` only runs tools the read-only policy (app/mcp_policy.py) allowed when the
session was opened. Order-capable tools can never be called through this class.

Auth supported: none, static bearer token, and MCP OAuth (browser consent, PKCE) through the
SDK's OAuthClientProvider. OAuth/bearer tokens are held in memory only (nothing is written to
disk), so after a restart the user reconnects.

NOT VERIFIED against the live Zerodha / INDmoney servers: that needs the owner's real account.
It IS tested against the local mock MCP server (scripts/mock_broker_mcp.py).
"""
from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

import mcp
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from app.mcp_policy import classify_tools

CONNECT_TIMEOUT = 20.0
OAUTH_TIMEOUT = 300.0
CALL_TIMEOUT = 60.0


class HubError(Exception):
    """Safe-to-show error message."""


class _MemoryStorage:
    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client_info: OAuthClientInformationFull | None = None

    async def get_tokens(self): return self.tokens
    async def set_tokens(self, tokens): self.tokens = tokens
    async def get_client_info(self): return self.client_info
    async def set_client_info(self, info): self.client_info = info


@dataclass
class Handle:
    connection_id: int
    status: str = "connecting"        # connecting | awaiting_authorization | connected | error | closed
    detail: str = ""
    tools: list[dict] = field(default_factory=list)
    auth_url: str | None = None
    oauth_state: str | None = None
    client: Any = None
    stop: asyncio.Event | None = None
    task: asyncio.Task | None = None
    auth_future: asyncio.Future | None = None


class McpHub:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._handles: dict[int, Handle] = {}

    # ---- loop plumbing ----
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, name="mcp-hub", daemon=True).start()
                self._loop = loop
            return self._loop

    def _submit(self, coro, timeout: float):
        fut = asyncio.run_coroutine_threadsafe(coro, self._ensure_loop())
        try:
            return fut.result(timeout)
        except TimeoutError as e:  # concurrent.futures.TimeoutError is TimeoutError on 3.11
            fut.cancel()
            raise HubError("The MCP server did not respond in time.") from e

    # ---- public API (called from sync request handlers) ----
    def snapshot(self, connection_id: int) -> Handle | None:
        return self._handles.get(connection_id)

    def connect(self, connection_id: int, url: str, *, auth_type: str, secret: str | None,
                redirect_uri: str) -> Handle:
        """Open (or reopen) a session. Returns once connected, failed, or waiting for user consent."""
        self.disconnect(connection_id)
        h = Handle(connection_id)
        self._handles[connection_id] = h
        self._submit(self._start(h, url, auth_type, secret, redirect_uri), 5)
        waited = 0.0
        while h.status == "connecting" and waited < CONNECT_TIMEOUT:
            threading.Event().wait(0.2)
            waited += 0.2
        if h.status == "connecting":
            h.status, h.detail = "error", "Timed out connecting to the MCP server."
        return h

    def disconnect(self, connection_id: int) -> None:
        h = self._handles.pop(connection_id, None)
        if h and h.stop is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(h.stop.set)
        if h:
            h.status = "closed"

    def complete_oauth(self, state: str, code: str, iss: str | None = None) -> bool:
        for h in self._handles.values():
            if h.oauth_state and h.oauth_state == state and h.auth_future is not None:
                from mcp.client.auth import AuthorizationCodeResult
                res = AuthorizationCodeResult(code=code, state=state, iss=iss)
                self._loop.call_soon_threadsafe(lambda f=h.auth_future, r=res: f.done() or f.set_result(r))
                return True
        return False

    def call_tool(self, connection_id: int, name: str, arguments: dict | None = None) -> Any:
        h = self._handles.get(connection_id)
        if h is None or h.status != "connected" or h.client is None:
            raise HubError("Not connected. Connect the broker first.")
        entry = next((t for t in h.tools if t["name"] == name), None)
        if entry is None or not entry["allowed"]:
            raise HubError(f"Tool '{name}' is not permitted: the app only uses read-only tools.")
        return self._submit(self._call(h, name, arguments or {}), CALL_TIMEOUT)

    # ---- coroutines on the hub loop ----
    async def _call(self, h: Handle, name: str, arguments: dict):
        return await h.client.call_tool(name, arguments)

    async def _start(self, h: Handle, url: str, auth_type: str, secret: str | None, redirect_uri: str) -> None:
        h.stop = asyncio.Event()
        h.auth_future = asyncio.get_running_loop().create_future()
        h.task = asyncio.create_task(self._serve(h, url, auth_type, secret, redirect_uri))

    async def _serve(self, h: Handle, url: str, auth_type: str, secret: str | None, redirect_uri: str) -> None:
        """Owns the session for its whole life (enter and exit happen in this one task)."""
        try:
            headers = {"Authorization": f"Bearer {secret}"} if auth_type == "bearer" and secret else None
            auth = None
            if auth_type == "oauth":
                auth = self._oauth_provider(h, url, redirect_uri)
            http = create_mcp_http_client(headers=headers, auth=auth)
            async with http:
                async with mcp.Client(streamable_http_client(url, http_client=http)) as client:
                    listing = await client.list_tools()
                    h.tools = classify_tools([(t.name, t.description or "") for t in listing.tools])
                    schemas = {t.name: (getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {})
                               for t in listing.tools}
                    for entry in h.tools:
                        entry["input_schema"] = schemas.get(entry["name"]) or {}
                    h.client = client
                    h.status, h.detail = "connected", "Connected."
                    await h.stop.wait()
            h.status = "closed"
        except asyncio.CancelledError:
            h.status = "closed"
            raise
        except BaseException as e:  # noqa: BLE001 - report any failure to the UI without secrets
            if h.status != "closed":
                h.status, h.detail = "error", _safe_error(e)
        finally:
            h.client = None

    def _oauth_provider(self, h: Handle, url: str, redirect_uri: str) -> OAuthClientProvider:
        async def redirect_handler(auth_url: str) -> None:
            h.auth_url = auth_url
            h.oauth_state = (parse_qs(urlparse(auth_url).query).get("state") or [None])[0]
            h.status, h.detail = "awaiting_authorization", "Open the authorization link and approve read-only access."

        async def callback_handler():
            res = await asyncio.wait_for(h.auth_future, OAUTH_TIMEOUT)
            h.status, h.detail = "connecting", "Finishing sign-in..."
            return res

        meta = OAuthClientMetadata(
            client_name="Systematic Portfolio Migration (local, read-only)",
            redirect_uris=[redirect_uri],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
        )
        return OAuthClientProvider(server_url=url, client_metadata=meta, storage=_MemoryStorage(),
                                   redirect_handler=redirect_handler, callback_handler=callback_handler)


def _safe_error(e: BaseException) -> str:
    """Short message for the UI. Unwraps exception groups; never includes headers or tokens."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    msg = f"{type(e).__name__}: {e}"
    return msg[:300]


hub = McpHub()
