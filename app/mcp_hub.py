"""MCP client sessions for the dashboard, built to work on serverless hosts (Vercel) as well as locally.

Nothing lives in process memory between requests. Everything that has to survive (status, tool list, OAuth
state, PKCE verifier, encrypted tokens) is stored in the `mcp_sessions` table, so a sign-in can start on one
instance and finish on another. Each operation opens a short MCP session, uses the stored tokens, and closes it.

Safety: `call_tool` only runs tools the read-only policy (app/mcp_policy.py) allowed when the connection was made.
Order-capable tools can never be called through this class.

Auth supported: none, static bearer token, and MCP OAuth (browser consent, PKCE). The SDK's OAuthClientProvider
performs discovery and client registration and builds the authorization link; we stop there, store the PKCE
verifier, and finish the code-for-token exchange ourselves when the provider redirects back (complete_oauth).
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import mcp
from mcp.client.auth import OAuthClientProvider
from mcp.client.auth import oauth2 as _oauth2
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from app import security
from app.db import connect as db_connect
from app.mcp_policy import classify_tools

CONNECT_TIMEOUT = 25.0
CALL_TIMEOUT = 60.0


class HubError(Exception):
    """Safe-to-show error message."""


class _AwaitUser(Exception):
    """Raised from the redirect handler: the authorization link is stored, stop and wait for the user."""


# The SDK keeps the PKCE verifier in a local variable. Capture it as it is generated so it can be stored.
_PKCE: contextvars.ContextVar = contextvars.ContextVar("spm_pkce", default=None)
_orig_generate = _oauth2.PKCEParameters.generate.__func__


def _capturing_generate(cls):
    p = _orig_generate(cls)
    _PKCE.set(p)
    return p


_oauth2.PKCEParameters.generate = classmethod(_capturing_generate)


class _QuietAwaitUser(logging.Filter):
    """The SDK logs a traceback whenever sign-in needs the user; that is our normal stop, not an error."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.exc_info and isinstance(record.exc_info[1], _AwaitUser))


logging.getLogger("mcp.client.auth.oauth2").addFilter(_QuietAwaitUser())


@dataclass
class Handle:
    connection_id: int
    status: str = "connecting"        # connecting | awaiting_authorization | connected | error | closed
    detail: str = ""
    tools: list[dict] = field(default_factory=list)
    auth_url: str | None = None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _DbStorage:
    """OAuth token storage backed by mcp_sessions (encrypted)."""

    def __init__(self, hub: "McpHub", cid: int) -> None:
        self.hub, self.cid = hub, cid

    async def get_tokens(self):
        raw = self.hub._get_secret(self.cid, "tokens_enc")
        return OAuthToken.model_validate_json(raw) if raw else None

    async def set_tokens(self, tokens):
        self.hub._set_secret(self.cid, "tokens_enc", tokens.model_dump_json(exclude_none=True))

    async def get_client_info(self):
        raw = self.hub._get_secret(self.cid, "client_info_enc")
        return OAuthClientInformationFull.model_validate_json(raw) if raw else None

    async def set_client_info(self, info):
        self.hub._set_secret(self.cid, "client_info_enc", info.model_dump_json(exclude_none=True))


class McpHub:
    def __init__(self) -> None:
        self._db: Path | None = None
        self._key: Path | None = None

    def configure(self, db_file: Path, key_file: Path) -> None:
        self._db, self._key = Path(db_file), Path(key_file)

    # ---- storage helpers ----
    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            raise HubError("MCP hub is not configured.")
        return db_connect(self._db)

    def _row(self, cid: int) -> sqlite3.Row | None:
        c = self._conn()
        try:
            return c.execute("SELECT * FROM mcp_sessions WHERE connection_id=?", (cid,)).fetchone()
        finally:
            c.close()

    def _save(self, cid: int, **fields) -> None:
        c = self._conn()
        try:
            c.execute("INSERT OR IGNORE INTO mcp_sessions(connection_id) VALUES (?)", (cid,))
            if fields:
                fields["updated_at"] = _now()
                cols = ", ".join(f"{k}=?" for k in fields)
                c.execute(f"UPDATE mcp_sessions SET {cols} WHERE connection_id=?", (*fields.values(), cid))
            c.commit()
        finally:
            c.close()

    def _get_secret(self, cid: int, col: str) -> str | None:
        r = self._row(cid)
        return security.decrypt(r[col], self._key) if r and r[col] else None

    def _set_secret(self, cid: int, col: str, value: str | None) -> None:
        self._save(cid, **{col: security.encrypt(value, self._key) if value else None})

    def _conn_info(self, cid: int) -> tuple[str, str, str | None]:
        c = self._conn()
        try:
            r = c.execute("SELECT url, auth_type, secret_enc FROM broker_connections WHERE connection_id=?",
                          (cid,)).fetchone()
        finally:
            c.close()
        if r is None:
            raise HubError("Connection not found.")
        secret = security.decrypt(r["secret_enc"], self._key) if r["secret_enc"] else None
        return r["url"], r["auth_type"], secret

    # ---- public API (called from sync request handlers) ----
    def snapshot(self, connection_id: int) -> Handle | None:
        r = self._row(connection_id)
        if r is None:
            return None
        return Handle(connection_id, r["status"], r["detail"], json.loads(r["tools_json"] or "[]"), r["auth_url"])

    def connect(self, connection_id: int, url: str, *, auth_type: str, secret: str | None,
                redirect_uri: str) -> Handle:
        """Open a session. Returns when connected, failed, or waiting for the user to approve access."""
        self._save(connection_id, status="connecting", detail="", auth_url=None, oauth_state=None,
                   code_verifier_enc=None, redirect_uri=redirect_uri)
        self._run_connect(connection_id, url, auth_type, secret, redirect_uri)
        return self.snapshot(connection_id)

    def disconnect(self, connection_id: int) -> None:
        c = self._conn()
        try:
            c.execute("DELETE FROM mcp_sessions WHERE connection_id=?", (connection_id,))
            c.commit()
        finally:
            c.close()

    def complete_oauth(self, state: str, code: str, iss: str | None = None) -> bool:
        """Second half of the sign-in: exchange the code for tokens (PKCE), then open the session."""
        if not state:
            return False
        c = self._conn()
        try:
            r = c.execute("SELECT * FROM mcp_sessions WHERE oauth_state=?", (state,)).fetchone()
        finally:
            c.close()
        if r is None:
            return False
        cid = r["connection_id"]
        try:
            verifier = security.decrypt(r["code_verifier_enc"], self._key) if r["code_verifier_enc"] else None
            info_raw = self._get_secret(cid, "client_info_enc")
            if not (verifier and info_raw and r["token_endpoint"]):
                raise HubError("The sign-in expired. Press Connect again.")
            info = OAuthClientInformationFull.model_validate_json(info_raw)
            data = {"grant_type": "authorization_code", "code": code, "redirect_uri": r["redirect_uri"],
                    "client_id": info.client_id, "code_verifier": verifier}
            if r["resource"]:
                data["resource"] = r["resource"]
            if info.client_secret:
                data["client_secret"] = info.client_secret
            resp = httpx.post(r["token_endpoint"], data=data, headers={"Accept": "application/json"}, timeout=20)
            if resp.status_code != 200:
                raise HubError(f"Token exchange failed (HTTP {resp.status_code}).")
            token = OAuthToken.model_validate_json(resp.text)
            self._save(cid, oauth_state=None, code_verifier_enc=None, auth_url=None, status="connecting",
                       detail="Finishing sign-in...")
            self._set_secret(cid, "tokens_enc", token.model_dump_json(exclude_none=True))
            url, auth_type, secret = self._conn_info(cid)
            self._run_connect(cid, url, auth_type, secret, r["redirect_uri"])
            h = self.snapshot(cid)
            self._mirror_status(cid, h)
            return h is not None and h.status == "connected"
        except Exception as e:  # noqa: BLE001
            self._save(cid, status="error", detail=_safe_error(e), oauth_state=None, code_verifier_enc=None)
            self._mirror_status(cid, self.snapshot(cid))
            return False

    def _mirror_status(self, cid: int, h: Handle | None) -> None:
        """Keep broker_connections in step after a sign-in that finished in the callback request."""
        if h is None:
            return
        c = self._conn()
        try:
            c.execute("UPDATE broker_connections SET status=?, status_detail=?, tools_json=?,"
                      " last_connected_at=COALESCE(?, last_connected_at) WHERE connection_id=?",
                      (h.status, h.detail, json.dumps(h.tools), _now() if h.status == "connected" else None, cid))
            c.commit()
        finally:
            c.close()

    def call_tool(self, connection_id: int, name: str, arguments: dict | None = None) -> Any:
        h = self.snapshot(connection_id)
        if h is None or h.status != "connected":
            raise HubError("Not connected. Connect the broker first.")
        entry = next((t for t in h.tools if t["name"] == name), None)
        if entry is None or not entry["allowed"]:
            raise HubError(f"Tool '{name}' is not permitted: the app only uses read-only tools.")
        url, auth_type, secret = self._conn_info(connection_id)
        expired = "The broker session expired. Press Connect and approve access again."
        try:
            return asyncio.run(asyncio.wait_for(
                self._call(connection_id, url, auth_type, secret, name, arguments or {}), CALL_TIMEOUT))
        except _AwaitUser as e:
            raise HubError(expired) from e
        except TimeoutError as e:
            raise HubError("The MCP server did not respond in time.") from e
        except BaseExceptionGroup as e:
            if _find(e, _AwaitUser):
                raise HubError(expired) from e
            raise HubError(_safe_error(e)) from e

    # ---- async internals ----
    def _run_connect(self, cid: int, url: str, auth_type: str, secret: str | None, redirect_uri: str) -> None:
        try:
            tools = asyncio.run(asyncio.wait_for(
                self._list(cid, url, auth_type, secret, redirect_uri), CONNECT_TIMEOUT))
            self._save(cid, status="connected", detail="Connected.", tools_json=json.dumps(tools), auth_url=None)
        except TimeoutError:
            self._save(cid, status="error", detail="Timed out connecting to the MCP server.")
        except BaseException as e:  # noqa: BLE001 - any failure is reported to the UI without secrets
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            row = self._row(cid)
            if row is not None and row["status"] == "awaiting_authorization":
                return                               # normal: waiting for the user to approve access
            self._save(cid, status="error", detail=_safe_error(e))

    @asynccontextmanager
    async def _client(self, cid: int, url: str, auth_type: str, secret: str | None, redirect_uri: str | None):
        headers = {"Authorization": f"Bearer {secret}"} if auth_type == "bearer" and secret else None
        auth = self._oauth_provider(cid, url, redirect_uri) if auth_type == "oauth" else None
        http = create_mcp_http_client(headers=headers, auth=auth)
        async with http:
            async with mcp.Client(streamable_http_client(url, http_client=http)) as client:
                yield client

    async def _list(self, cid: int, url: str, auth_type: str, secret: str | None, redirect_uri: str) -> list[dict]:
        async with self._client(cid, url, auth_type, secret, redirect_uri) as client:
            listing = await client.list_tools()
        tools = classify_tools([(t.name, t.description or "") for t in listing.tools])
        schemas = {t.name: (getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {})
                   for t in listing.tools}
        for entry in tools:
            entry["input_schema"] = schemas.get(entry["name"]) or {}
        return tools

    async def _call(self, cid: int, url: str, auth_type: str, secret: str | None, name: str, arguments: dict):
        row = self._row(cid)
        async with self._client(cid, url, auth_type, secret, row["redirect_uri"] if row else None) as client:
            return await client.call_tool(name, arguments)

    def _oauth_provider(self, cid: int, url: str, redirect_uri: str | None) -> OAuthClientProvider:
        hub = self
        holder: dict[str, OAuthClientProvider] = {}

        async def redirect_handler(auth_url: str) -> None:
            if not redirect_uri:
                raise _AwaitUser()
            ctx = holder["p"].context
            pkce = _PKCE.get()
            state = (parse_qs(urlparse(auth_url).query).get("state") or [None])[0]
            meta = ctx.oauth_metadata
            resource = ctx.get_resource_url() if ctx.should_include_resource_param(ctx.protocol_version) else None
            hub._save(cid, status="awaiting_authorization", auth_url=auth_url, oauth_state=state,
                      token_endpoint=str(meta.token_endpoint) if meta and meta.token_endpoint else None,
                      resource=resource, redirect_uri=redirect_uri,
                      detail="Open the authorization link and approve read-only access.")
            if pkce is not None:
                hub._set_secret(cid, "code_verifier_enc", pkce.code_verifier)
            raise _AwaitUser()

        async def callback_handler():
            raise _AwaitUser()                        # never reached: redirect_handler always stops first

        client_meta = OAuthClientMetadata(
            client_name="Systematic Portfolio Migration (read-only)",
            redirect_uris=[redirect_uri or "http://127.0.0.1/unused"],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
        )
        p = OAuthClientProvider(server_url=url, client_metadata=client_meta, storage=_DbStorage(self, cid),
                                redirect_handler=redirect_handler, callback_handler=callback_handler)
        holder["p"] = p
        return p


def _find(e: BaseException, kind: type) -> bool:
    if isinstance(e, kind):
        return True
    return isinstance(e, BaseExceptionGroup) and any(_find(x, kind) for x in e.exceptions)


def _safe_error(e: BaseException) -> str:
    """Short message for the UI. Unwraps exception groups; never includes headers or tokens."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    msg = f"{type(e).__name__}: {e}"
    return msg[:300]


hub = McpHub()
