"""FastAPI app. Run with:  uvicorn app.main:app --reload"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app import config, security
from app.adapters.csv_adapter import CsvAdapter
from app.data_loader import load_reference_data
from app.db import connect, init_db
from app.mcp_hub import hub
from app.persist import BlobSync
from app.services import brokers, probe, reports, targets
from app.services.analysis import run_analysis

COOKIE = "spm_session"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

WORKFLOW = [
    ("User registration / login", "Working", "Email + password (PBKDF2), HttpOnly session cookie. Password reset not built."),
    ("Connect brokerage account", "Working", "Built-in mock, local mock MCP server; Zerodha / INDmoney / custom MCP over HTTP."),
    ("Broker authentication", "Partial", "Bearer token and MCP OAuth implemented; not verified against live brokers."),
    ("MCP / API integration", "Working", "MCP client with read-only tool policy (order tools blocked). Tested on the local mock server."),
    ("Retrieve portfolio holdings", "Working", "Sync pulls holdings via read-only MCP tools, or reads the sample CSV."),
    ("Asset classification", "Working", "From the instrument master (demo + NSE mapping)."),
    ("Sector classification", "Working", "Funds are looked through to sector weights."),
    ("Historical market analytics", "Partial", "Valuation history only; no price analytics yet."),
    ("Buffett-inspired valuation engine", "Partial", "P/E percentile vs own history + quality tag. No intrinsic value yet."),
    ("Asset allocation engine", "Working", "Current vs target range per asset class."),
    ("Sector migration engine", "Working", "Cap + valuation + quality rules."),
    ("Portfolio risk assessment", "Partial", "Concentration only; no volatility or drawdown yet."),
    ("Generate recommendations", "Working", "Rule-based, each with a rationale."),
    ("Portfolio simulation", "Planned", "What-if changes without trading."),
    ("Save analysis snapshot", "Working", "Immutable, enforced by database triggers."),
    ("Dashboard and analysis history", "Working", ""),
    ("Compare previous reports", "Working", ""),
]


class Credentials(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(min_length=1, max_length=200)
    name: str | None = Field(default=None, max_length=80)


class NewConnection(BaseModel):
    provider: str
    label: str | None = Field(default=None, max_length=80)
    url: str | None = Field(default=None, max_length=500)
    auth_type: str | None = None
    token: str | None = Field(default=None, max_length=4000)


class IncludeBody(BaseModel):
    include: bool


class DedupeBody(BaseModel):
    enabled: bool


class TargetBody(BaseModel):
    asset_class: str = Field(min_length=1, max_length=60)
    min: float
    max: float


class TargetReset(BaseModel):
    asset_class: str = Field(min_length=1, max_length=60)


def create_app(db_path: Path | None = None, data_dir: Path | None = None,
               holdings_path: Path | None = None) -> FastAPI:
    db_file = Path(db_path or config.DB_PATH)
    holdings_file = Path(holdings_path or config.HOLDINGS_PATH)
    key_file = db_file.with_name(db_file.stem + ".secret.key")
    blob = BlobSync()                 # no-op unless a Vercel Blob store is connected (BLOB_READ_WRITE_TOKEN)
    blob.pull(db_file)
    init_db(db_file)
    blob.push(db_file)
    hub.configure(db_file, key_file)
    failures: dict[str, list[float]] = {}     # login throttling: key -> recent failure times

    app = FastAPI(title="Systematic Portfolio Migration", version="0.2.0")

    @app.middleware("http")
    async def shared_database(request: Request, call_next):
        # Serverless: fetch the latest database before an API call, store it again if the call changed it.
        if not blob.enabled or not request.url.path.startswith("/api/"):
            return await call_next(request)
        await run_in_threadpool(blob.pull, db_file)
        response = await call_next(request)
        await run_in_threadpool(blob.push, db_file)
        return response

    def public_base(request: Request) -> str:
        env = os.environ.get("SPM_PUBLIC_URL")
        if env:
            return env.rstrip("/")
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc)
        return f"{proto}://{host.split(',')[0].strip()}"

    def conn():
        c = connect(db_file)
        try:
            yield c
        finally:
            c.close()

    def user(request: Request, c=Depends(conn)):
        token = request.cookies.get(COOKIE)
        if token:
            row = c.execute(
                "SELECT u.user_id, u.name, u.email, s.expires_at FROM sessions s JOIN users u USING(user_id)"
                " WHERE s.token_hash=?", (security.hash_token(token),)).fetchone()
            if row and row["expires_at"] > datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"):
                return dict(row)
        raise HTTPException(status_code=401, detail="Please sign in.")

    def throttled(key: str) -> bool:
        now = time.time()
        failures[key] = [t for t in failures.get(key, []) if now - t < 300]
        return len(failures[key]) >= 5

    def start_session(c, response: Response, request: Request, user_id: int) -> None:
        token, h = security.new_session_token()
        now = datetime.now(timezone.utc)
        c.execute("INSERT INTO sessions(token_hash,user_id,created_at,expires_at,user_agent) VALUES (?,?,?,?,?)",
                  (h, user_id, now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                   (now + timedelta(days=security.SESSION_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   (request.headers.get("user-agent") or "")[:200]))
        c.commit()
        response.set_cookie(COOKIE, token, httponly=True, samesite="lax", max_age=security.SESSION_DAYS * 86400, path="/")

    # ---------- auth ----------
    @app.post("/api/auth/register")
    def register(body: Credentials, request: Request, response: Response, c=Depends(conn)):
        email = body.email.strip().lower()
        if not EMAIL_RE.match(email):
            raise HTTPException(400, "Enter a valid email address.")
        if len(body.password) < 8:
            raise HTTPException(400, "Password must be at least 8 characters.")
        if c.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
            raise HTTPException(400, "That email is already registered.")
        cur = c.execute("INSERT INTO users(name,email,password_hash,created_at) VALUES (?,?,?,?)",
                        ((body.name or email.split("@")[0]).strip()[:80], email, security.hash_password(body.password),
                         datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
        c.commit()
        start_session(c, response, request, cur.lastrowid)
        brokers.audit(c, cur.lastrowid, "register")
        return {"user_id": cur.lastrowid, "email": email, "name": body.name or email.split("@")[0]}

    @app.post("/api/auth/login")
    def login(body: Credentials, request: Request, response: Response, c=Depends(conn)):
        email = body.email.strip().lower()
        key = f"{email}|{request.client.host if request.client else ''}"
        if throttled(key):
            raise HTTPException(429, "Too many failed attempts. Wait a few minutes and try again.")
        row = c.execute("SELECT user_id,name,password_hash FROM users WHERE email=?", (email,)).fetchone()
        if not row or not row["password_hash"] or not security.verify_password(body.password, row["password_hash"]):
            failures.setdefault(key, []).append(time.time())
            brokers.audit(c, row["user_id"] if row else None, "login_failed")
            raise HTTPException(401, "Wrong email or password.")
        failures.pop(key, None)
        start_session(c, response, request, row["user_id"])
        brokers.audit(c, row["user_id"], "login")
        return {"user_id": row["user_id"], "email": email, "name": row["name"]}

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, c=Depends(conn)):
        token = request.cookies.get(COOKIE)
        if token:
            c.execute("DELETE FROM sessions WHERE token_hash=?", (security.hash_token(token),))
            c.commit()
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.post("/api/auth/logout-all")
    def logout_all(response: Response, u=Depends(user), c=Depends(conn)):
        c.execute("DELETE FROM sessions WHERE user_id=?", (u["user_id"],))
        c.commit()
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(u=Depends(user)):
        return {"user_id": u["user_id"], "email": u["email"], "name": u["name"]}

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    # ---------- analysis ----------
    @app.get("/api/dashboard")
    def api_dashboard(u=Depends(user), c=Depends(conn)):
        return reports.dashboard(c, u["user_id"])

    @app.post("/api/analysis/run")
    def api_run(u=Depends(user), c=Depends(conn)):
        try:
            ref = load_reference_data(data_dir)
            ref.config = {**ref.config, "asset_targets": targets.effective(c, u["user_id"], ref.config["asset_targets"])[0]}
            adapter = brokers.active_adapter(c, u["user_id"], ref.instruments) or CsvAdapter(holdings_file)
            aid = run_analysis(c, adapter, ref, user_id=u["user_id"])
            return {"analysis_id": aid, "holdings_source": adapter.name}
        except (FileNotFoundError, ValueError, KeyError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        except NotImplementedError as e:
            raise HTTPException(status_code=501, detail=str(e))

    @app.get("/api/analysis")
    def api_list(u=Depends(user), c=Depends(conn)):
        return reports.list_runs(c, u["user_id"])

    @app.get("/api/analysis/{analysis_id}")
    def api_report(analysis_id: int, u=Depends(user), c=Depends(conn)):
        r = reports.get_report(c, u["user_id"], analysis_id)
        if r is None:
            raise HTTPException(status_code=404, detail="Analysis not found")
        return r

    @app.get("/api/compare")
    def api_compare(a: int, b: int, u=Depends(user), c=Depends(conn)):
        r = reports.compare(c, u["user_id"], a, b)
        if r is None:
            raise HTTPException(status_code=404, detail="Analysis not found")
        return r

    @app.get("/api/settings")
    def api_settings(u=Depends(user), c=Depends(conn)):
        ref = load_reference_data(data_dir)
        return {"holdings_file": str(holdings_file), "reference_data_label": ref.label,
                "is_demo": ref.is_demo, "config": ref.config, "user": {"name": u["name"], "email": u["email"]},
                **targets.snapshot(c, u["user_id"], ref.config["asset_targets"])}

    # ---------- asset-class targets (per user, editable) ----------
    def _defaults() -> dict:
        return config.load_config(data_dir)["asset_targets"]

    @app.get("/api/targets")
    def api_targets(u=Depends(user), c=Depends(conn)):
        return targets.snapshot(c, u["user_id"], _defaults())

    @app.put("/api/targets")
    def api_target_set(body: TargetBody, u=Depends(user), c=Depends(conn)):
        out = run_guarded(targets.set_target, c, u["user_id"], body.asset_class, body.min, body.max, _defaults())
        brokers.audit(c, u["user_id"], "target_set", f"{body.asset_class[:40]} {body.min}-{body.max}")
        return out

    @app.post("/api/targets/reset")
    def api_target_reset(body: TargetReset, u=Depends(user), c=Depends(conn)):
        out = run_guarded(targets.reset_target, c, u["user_id"], body.asset_class, _defaults())
        brokers.audit(c, u["user_id"], "target_reset", body.asset_class[:40])
        return out

    @app.get("/api/targets/history")
    def api_target_history(u=Depends(user), c=Depends(conn)):
        return targets.history(c, u["user_id"])

    @app.get("/api/workflow")
    def api_workflow(u=Depends(user)):
        return [{"step": s, "status": st, "note": n} for s, st, n in WORKFLOW]

    # ---------- brokers / MCP (read-only) ----------
    def run_guarded(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/brokers")
    def api_brokers(u=Depends(user), c=Depends(conn)):
        providers = [{"id": k, **{x: v[x] for x in ("label", "transport", "url", "auth_type", "verified", "note")}}
                     for k, v in brokers.PROVIDERS.items()]
        conns = brokers.list_connections(c, u["user_id"])
        ref = load_reference_data(data_dir)
        return {"providers": providers, "connections": conns,
                "overlap": brokers.overlap_report(c, u["user_id"], ref.instruments)}

    @app.post("/api/brokers")
    def api_broker_create(body: NewConnection, u=Depends(user), c=Depends(conn)):
        return run_guarded(brokers.create_connection, c, u["user_id"], body.provider, label=body.label, url=body.url,
                           auth_type=body.auth_type, token=body.token, key_file=key_file)

    @app.post("/api/brokers/{cid}/connect")
    def api_broker_connect(cid: int, request: Request, u=Depends(user), c=Depends(conn)):
        redirect = public_base(request) + "/api/mcp/oauth/callback"
        return run_guarded(brokers.connect, c, u["user_id"], cid, redirect_uri=redirect, key_file=key_file)

    @app.get("/api/brokers/{cid}")
    def api_broker_get(cid: int, u=Depends(user), c=Depends(conn)):
        return run_guarded(lambda: brokers.view(c, brokers._get(c, u["user_id"], cid)))

    @app.post("/api/brokers/{cid}/login-link")
    def api_broker_login(cid: int, u=Depends(user), c=Depends(conn)):
        return run_guarded(brokers.login_link, c, u["user_id"], cid)

    @app.post("/api/brokers/{cid}/sync")
    def api_broker_sync(cid: int, u=Depends(user), c=Depends(conn)):
        return run_guarded(brokers.sync, c, u["user_id"], cid)

    @app.post("/api/brokers/{cid}/include")
    def api_broker_include(cid: int, body: IncludeBody, u=Depends(user), c=Depends(conn)):
        return run_guarded(brokers.set_included, c, u["user_id"], cid, body.include)

    @app.post("/api/brokers/{cid}/probe")
    def api_broker_probe(cid: int, u=Depends(user), c=Depends(conn)):
        return run_guarded(probe.probe, c, u["user_id"], cid)

    @app.post("/api/brokers/{cid}/dedupe")
    def api_broker_dedupe(cid: int, body: DedupeBody, u=Depends(user), c=Depends(conn)):
        return run_guarded(brokers.set_dedupe, c, u["user_id"], cid, body.enabled)

    @app.post("/api/brokers/{cid}/disconnect")
    def api_broker_disconnect(cid: int, u=Depends(user), c=Depends(conn)):
        return run_guarded(brokers.disconnect, c, u["user_id"], cid)

    @app.delete("/api/brokers/{cid}")
    def api_broker_delete(cid: int, u=Depends(user), c=Depends(conn)):
        run_guarded(brokers.delete_connection, c, u["user_id"], cid)
        return {"ok": True}

    @app.get("/api/mcp/oauth/callback", response_class=HTMLResponse)
    def oauth_callback(state: str = "", code: str = "", error: str = "", iss: str | None = None):
        # The state value is a one-time random secret created for the pending connection.
        ok = bool(code) and not error and hub.complete_oauth(state, code, iss)
        msg = ("Authorized. You can close this tab and return to the dashboard." if ok
               else "Authorization failed or expired. Close this tab and try Connect again.")
        return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>SPM</title><body style='font-family:sans-serif;"
                            f"padding:2rem'><h3>{msg}</h3></body>")

    @app.get("/api/audit")
    def api_audit(u=Depends(user), c=Depends(conn)):
        rows = c.execute("SELECT event,detail,created_at FROM audit_logs WHERE user_id=? ORDER BY id DESC LIMIT 30",
                         (u["user_id"],)).fetchall()
        return [dict(r) for r in rows]

    @app.get("/")
    def index():
        return FileResponse(config.STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
    return app


app = create_app()
