"""HTTP API: ICP intake, the approval queue, the CRM activity log, opt-out, and measured statistics.

Writes require the API token, except in demo mode, where the sandbox (sample leads, rule-based model, dry-run mailer) makes
them harmless and they are rate limited per IP.
"""
from __future__ import annotations

import collections
import hashlib
import hmac
import html
import logging
import threading
import time
from contextlib import asynccontextmanager
from typing import Callable

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import __version__, review
from .config import Settings
from .db import DB
from .mailer import make_mailer
from .csv_import import CsvError, MAX_CHARS, domain_of, parse_csv
from .pipeline import create_icp, retry_lead, store_candidates
from .privacy import forget_person
from .sending import drain, read_token, send_draft, suppress, verify_token
from .sources import EMAIL_RE, ICP


class IcpIn(BaseModel):
    name: str = Field(default="My ICP", max_length=80)
    industry: str = Field(default="", max_length=60)
    min_size: int | None = Field(default=None, ge=1, le=1_000_000)
    max_size: int | None = Field(default=None, ge=1, le=1_000_000)
    titles: list[str] = Field(default_factory=list, max_length=10)
    offer: str = Field(max_length=600, min_length=10)
    wanted: int = Field(default=10, ge=1, le=25)


class CsvImportIn(BaseModel):
    name: str = Field(default="CSV import", max_length=80)
    offer: str = Field(max_length=600, min_length=10)
    csv: str = Field(max_length=MAX_CHARS)


class ApproveIn(BaseModel):
    """`subject` and `body` are the text on the reviewer's screen: it is saved and approved in one step."""
    override: bool = False
    subject: str | None = Field(default=None, max_length=200)
    body: str | None = Field(default=None, max_length=4000)


class RejectIn(BaseModel):
    reason: str = Field(default="", max_length=300)


class EditIn(BaseModel):
    subject: str = Field(max_length=200)
    body: str = Field(max_length=4000)


class SuppressIn(BaseModel):
    email: str | None = Field(default=None, max_length=200)
    domain: str | None = Field(default=None, max_length=200)
    reason: str = Field(default="manual", max_length=120)


class ForgetIn(BaseModel):
    email: str = Field(max_length=200)


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, collections.deque] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_s: int = 60) -> bool:
        if limit <= 0:
            return True
        now = time.monotonic()
        with self._lock:
            q = self._hits.setdefault(key, collections.deque())
            while q and now - q[0] > window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self._hits) > 5000:
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] <= window_s}
            return True


def client_ip(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or request.headers.get("x-real-ip") or (request.client.host if request.client else "?")


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())  # bytes: compare_digest refuses non-ASCII text


def create_app(settings: Settings | None = None, enqueue_icp: Callable[[int], None] | None = None,
               enqueue_lead: Callable[[int], None] | None = None) -> FastAPI:
    s = settings or Settings()
    db = DB(s.database_url)
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not s.demo_mode and not s.api_token:
            raise RuntimeError("SCOUTLINE_API_TOKEN must be set when SCOUTLINE_DEMO_MODE is off: lead data would be public without it")
        db.init()
        yield

    app = FastAPI(title="Scoutline", version=__version__, lifespan=lifespan)
    limiter = RateLimiter()
    app.state.settings, app.state.db = s, db

    def enqueue(icp_id: int) -> None:
        if enqueue_icp:
            enqueue_icp(icp_id)
        else:
            from .tasks import run_icp
            run_icp.delay(icp_id)

    def enqueue_one(lead_id: int) -> None:
        if enqueue_lead:
            enqueue_lead(lead_id)
        else:
            from .tasks import process_lead_task
            process_lead_task.delay(lead_id)

    def sign(text: str) -> str:
        return hmac.new(s.secret.encode(), text.encode(), hashlib.sha256).hexdigest()

    def visitor(request: Request) -> str:
        """Who a rate limit applies to. The UI calls from one address for everyone, so it names the visitor and signs the name."""
        name = request.headers.get("x-visitor", "")
        return name if name and _same(request.headers.get("x-visitor-sig", ""), sign(f"visitor:{name}")) else client_ip(request)

    def workspace(request: Request) -> str:
        """Whose data a request may see and change. The UI signs the visitor's workspace; a direct call gets one for its address."""
        if not s.demo_mode:
            return ""
        name = request.headers.get("x-workspace", "")
        if name and _same(request.headers.get("x-workspace-sig", ""), sign(f"workspace:{name}")):
            return name
        return "ip-" + sign(f"address:{client_ip(request)}")[:24]

    def own_lead(lead_id: int, ws: str = Depends(workspace)) -> None:
        if db.one("SELECT 1 FROM leads WHERE id = %s AND workspace = %s", (lead_id, ws)) is None:
            raise HTTPException(404, "lead not found")

    def own_draft(draft_id: int, ws: str = Depends(workspace)) -> None:
        if db.one("SELECT 1 FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE d.id = %s AND l.workspace = %s", (draft_id, ws)) is None:
            raise HTTPException(404, "draft not found")

    def require_token(x_api_token: str | None = Header(default=None)) -> None:
        if not s.api_token or not x_api_token or not _same(x_api_token, s.api_token):
            raise HTTPException(401, "a valid X-API-Token header is required")

    def require_read(x_api_token: str | None = Header(default=None)) -> None:
        if not s.demo_mode:  # the sandbox holds only fictional leads; anything else is personal data
            require_token(x_api_token)

    def require_write(request: Request, x_api_token: str | None = Header(default=None)) -> None:
        if s.demo_mode:
            if not limiter.allow("w:" + visitor(request), 60):
                raise HTTPException(429, "rate limit")
            return
        require_token(x_api_token)

    @app.get("/healthz")
    def healthz() -> dict:
        db.one("SELECT 1")
        return {"status": "ok"}

    @app.get("/api/status")
    def status() -> dict:
        mailer = make_mailer(s)
        from .runtime import make_llm
        return {"version": __version__, "demo_mode": s.demo_mode, "can_reset": s.demo_mode and not s.keep_data, "sources": "sample (fictional)" if (s.demo_mode or not s.apollo_key) else "apollo",
                "model": "rule-based demo model (no LLM)" if s.demo_mode else (s.research_model if make_llm(s) else "not configured"),
                "mailer": mailer.name, "real_sending": s.can_send_for_real, "csv_import": not s.demo_mode, "max_csv_leads": s.max_csv_leads, "sending_blockers": [] if s.can_send_for_real else s.sending_blockers(),
                "limits": {"daily_send_cap": s.daily_send_cap, "min_send_interval_s": s.min_send_interval_s,
                           "per_company_cooldown_days": s.per_domain_cooldown_days, "max_leads_per_icp": s.max_leads_per_icp,
                           "max_cost_per_lead_usd": s.max_cost_per_lead_usd}}

    @app.post("/api/icps", dependencies=[Depends(require_write)])
    def new_icp(body: IcpIn, request: Request, ws: str = Depends(workspace)) -> dict:
        if s.demo_mode and not limiter.allow("icp:" + visitor(request), 6, 3600):
            raise HTTPException(429, "the demo allows 6 searches per hour per visitor")
        titles = [t.strip() for t in body.titles if t.strip()]
        icp_id = create_icp(db, ICP(name=body.name, industry=body.industry, min_size=body.min_size, max_size=body.max_size,
                                    titles=titles, offer=body.offer, wanted=body.wanted), ws)
        enqueue(icp_id)
        return {"id": icp_id}

    @app.post("/api/leads/import", dependencies=[Depends(require_write)])
    def import_leads(body: CsvImportIn) -> dict:
        """Import leads from CSV text. They pass the same compliance filters as any other source, then are researched and drafted."""
        if s.demo_mode:
            raise HTTPException(403, "CSV import is disabled in the public sandbox: it should never hold real people's data")
        try:
            parsed = parse_csv(body.csv)
        except CsvError as exc:
            raise HTTPException(422, str(exc)) from exc
        cap = s.max_csv_leads
        icp_id = create_icp(db, ICP(name=body.name, industry="", offer=body.offer, wanted=min(len(parsed.candidates), cap) or 1))
        db.run("UPDATE icps SET status = 'running' WHERE id = %s", (icp_id,))
        ids, rejected = store_candidates(db, s, icp_id, parsed.candidates, cap)
        db.run("UPDATE icps SET found = %s, status = 'done' WHERE id = %s", (len(ids), icp_id))
        for lead_id in ids:
            enqueue_one(lead_id)
        more = max(0, len(parsed.candidates) - len(ids) - len(rejected))
        return {"id": icp_id, "imported": len(ids), "recognised_columns": parsed.columns,
                "rejected": parsed.rejected + [{"row": None, **r} for r in rejected],
                "not_imported_over_cap": more, "cap": cap,
                "rows_in_file": parsed.total_rows, "file_truncated": parsed.truncated}

    @app.get("/api/icps/{icp_id}", dependencies=[Depends(require_read)])
    def get_icp(icp_id: int, ws: str = Depends(workspace)) -> dict:
        icp = db.one("SELECT * FROM icps WHERE id = %s AND workspace = %s", (icp_id, ws))
        if icp is None:
            raise HTTPException(404, "ICP not found")
        counts = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) AS n FROM leads WHERE icp_id = %s GROUP BY status", (icp_id,))}
        return {**icp, "lead_counts": counts}

    @app.get("/api/leads", dependencies=[Depends(require_read)])
    def leads(icp_id: int | None = None, status: str | None = None, limit: int = 100, ws: str = Depends(workspace)) -> list[dict]:
        sql = ("SELECT l.id, l.icp_id, l.first_name, l.last_name, l.title, l.email, l.company_name, l.company_domain, l.company_size, l.industry, "
               "l.status, l.error, l.total_ms, l.cost_usd, l.source FROM leads l WHERE l.workspace = %s ")
        params: list = [ws]
        if icp_id is not None:
            sql += "AND l.icp_id = %s "
            params.append(icp_id)
        if status:
            sql += "AND l.status = %s "
            params.append(status)
        sql += "ORDER BY l.id DESC LIMIT %s"
        params.append(min(max(limit, 1), 500))
        return db.all(sql, params)

    @app.get("/api/drafts", dependencies=[Depends(require_read)])
    def drafts(status: str | None = "pending", icp_id: int | None = None, limit: int = 100, ws: str = Depends(workspace)) -> list[dict]:
        sql = ("SELECT d.id, d.lead_id, d.subject, d.body, d.claims, d.checks, d.status, d.edited, d.reject_reason, d.created_at, d.sent_at, d.provider, "
               "d.error, row_to_json(l.*) AS lead, b.facts, b.tool_calls FROM drafts d JOIN leads l ON l.id = d.lead_id "
               "LEFT JOIN briefs b ON b.lead_id = d.lead_id WHERE l.workspace = %s ")
        params: list = [ws]
        if status and status != "all":
            sql += "AND d.status = %s "
            params.append(status)
        if icp_id is not None:
            sql += "AND l.icp_id = %s "
            params.append(icp_id)
        sql += "ORDER BY d.id DESC LIMIT %s"
        params.append(min(max(limit, 1), 200))
        rows = db.all(sql, params)
        for r in rows:  # keep the payload small and never expose internals the UI does not need
            r["lead"] = {k: r["lead"][k] for k in ("id", "first_name", "last_name", "title", "email", "company_name", "company_domain", "company_size", "industry", "source")}
        return rows

    @app.post("/api/drafts/{draft_id}/approve", dependencies=[Depends(require_write), Depends(own_draft)])
    def approve(draft_id: int, body: ApproveIn) -> dict:
        mailer = make_mailer(s)
        try:
            out = review.approve(db, draft_id, body.override, body.subject, body.body, mailer.name)
        except review.ReviewError as exc:
            raise HTTPException(409, str(exc)) from exc
        if mailer.name == "dry-run":
            status_, detail = send_draft(db, s, draft_id, mailer)
        else:
            from .tasks import send_now
            send_now.delay(draft_id)
            status_, detail = "queued", "queued for sending within the rate limits"
        return {**out, "send_status": status_, "send_detail": detail, "mailer": mailer.name}

    @app.post("/api/drafts/{draft_id}/reject", dependencies=[Depends(require_write), Depends(own_draft)])
    def reject(draft_id: int, body: RejectIn) -> dict:
        try:
            return review.reject(db, draft_id, body.reason)
        except review.ReviewError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/drafts/{draft_id}/retry", dependencies=[Depends(require_write), Depends(own_draft)])
    def retry_draft(draft_id: int) -> dict:
        try:
            return review.retry(db, draft_id)
        except review.ReviewError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/leads/{lead_id}/retry", dependencies=[Depends(require_write), Depends(own_lead)])
    def retry_one_lead(lead_id: int) -> dict:
        if not retry_lead(db, lead_id):
            raise HTTPException(409, "only failed or skipped leads can be retried")
        enqueue_one(lead_id)
        return {"id": lead_id, "status": "new"}

    @app.post("/api/drafts/{draft_id}/edit", dependencies=[Depends(require_write), Depends(own_draft)])
    def edit(draft_id: int, body: EditIn) -> dict:
        try:
            return review.edit(db, draft_id, body.subject, body.body)
        except review.ReviewError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/activity", dependencies=[Depends(require_read)])
    def activity(limit: int = 100, lead_id: int | None = None, ws: str = Depends(workspace)) -> list[dict]:
        sql = "SELECT e.id, e.at, e.kind, e.lead_id, e.draft_id, e.detail, l.company_name FROM events e LEFT JOIN leads l ON l.id = e.lead_id WHERE e.workspace = %s "
        params: list = [ws]
        if lead_id is not None:
            sql += "AND e.lead_id = %s "
            params.append(lead_id)
        sql += "ORDER BY e.id DESC LIMIT %s"
        params.append(min(max(limit, 1), 500))
        return db.all(sql, params)

    @app.get("/api/stats", dependencies=[Depends(require_read)])
    def stats(ws: str = Depends(workspace)) -> dict:
        return review.stats(db, ws)

    @app.post("/api/suppressions", dependencies=[Depends(require_write)])
    def add_suppression(body: SuppressIn, ws: str = Depends(workspace)) -> dict:
        email, given = (body.email or "").strip(), (body.domain or "").strip()
        if not email and not given:
            raise HTTPException(422, "give an email or a domain")
        if email and not EMAIL_RE.match(email):
            raise HTTPException(422, "that is not a valid email address")
        domain = domain_of(given.lstrip("@"))
        if given and not domain:
            raise HTTPException(422, "that is not a valid domain")
        if email:
            suppress(db, body.reason, email=email, workspace=ws)
        if domain:
            suppress(db, body.reason, domain=domain, workspace=ws)
        return {"ok": True}

    @app.post("/api/people/forget", dependencies=[Depends(require_write)])
    def forget(body: ForgetIn, ws: str = Depends(workspace)) -> dict:
        """Delete everything stored about a person, and add the address to the opt-out list."""
        email = body.email.strip()
        if not EMAIL_RE.match(email):
            raise HTTPException(422, "that is not a valid email address")
        try:
            return forget_person(db, email, ws)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/drain", dependencies=[Depends(require_write)])
    def drain_now() -> dict:
        return drain(db, s, make_mailer(s))

    @app.post("/api/demo/reset")
    def demo_reset(request: Request, ws: str = Depends(workspace)) -> dict:
        if not s.demo_mode:
            raise HTTPException(404, "only available in demo mode")
        if s.keep_data:
            raise HTTPException(403, "this copy keeps its data (SCOUTLINE_KEEP_DATA is set)")
        if not limiter.allow("reset:" + visitor(request), 3, 3600):
            raise HTTPException(429, "rate limit")
        with db.tx() as t:  # only the caller's workspace; briefs and drafts go with their leads
            for table in ("events", "leads", "icps", "suppressions"):
                t.run(f"DELETE FROM {table} WHERE workspace = %s", (ws,))
        return {"ok": True}

    # --- opt-out (public) ------------------------------------------------------------------------------------------
    def _page(msg: str, form_token: str | None = None) -> HTMLResponse:
        form = (f"<form method='post'><button type='submit' style='font-size:1rem;padding:.6rem 1.2rem'>Confirm opt-out</button></form>"
                if form_token else "")
        return HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                            f"<title>Opt out</title><body style='font-family:system-ui;max-width:32rem;margin:4rem auto;padding:0 1rem'>"
                            f"<h1>Email preferences</h1><p>{html.escape(msg)}</p>{form}</body>")

    @app.get("/u/{token}", response_class=HTMLResponse)
    def optout_page(token: str) -> HTMLResponse:
        email = verify_token(s, token)
        if not email:
            return _page("This opt-out link is not valid.")
        return _page(f"Stop all email from us to {email}?", form_token=token)

    @app.post("/u/{token}", response_class=HTMLResponse)
    def optout_confirm(token: str) -> HTMLResponse:  # also the target of List-Unsubscribe-Post one-click
        found = read_token(s, token)
        if not found:
            raise HTTPException(400, "invalid opt-out link")
        email, ws = found
        suppress(db, "opted out", email=email, workspace=ws)
        return _page(f"Done. {email} will not receive any more email from us.")

    return app


def get_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return create_app()
