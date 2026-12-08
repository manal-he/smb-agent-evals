"""FastAPI service: inbound-e-mail webhook, run inspection, human approvals, demo UI.

Auth model (fail closed):
* ``POST /webhooks/inbound-email`` accepts ``X-Signature: sha256=<hex HMAC of the raw body>``
  or ``X-Webhook-Token: <secret>``, both keyed by ``SMB_WEBHOOK_SECRET``. Without a configured
  secret the webhook is refused unless ``SMB_ENV`` is ``dev``/``test``.
* Every other ``/api``-style route needs ``Authorization: Bearer <SMB_API_TOKEN>``, with the
  same dev-only exemption.
"""

# No `from __future__ import annotations`: FastAPI must resolve the local `Svc` alias at runtime.
import hashlib
import hmac
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from smb_agent import __version__
from smb_agent.agent.service import AgentService
from smb_agent.config import Settings, get_settings
from smb_agent.domain.models import EmailMessage

log = logging.getLogger("smb_agent.api")
MAX_BODY_BYTES = 256 * 1024


class InboundEmail(BaseModel):
    """Either a ``message_id`` already in the mailbox, or the e-mail itself (demo backend)."""

    message_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]{1,64}$")
    sender: str | None = Field(default=None, alias="from", max_length=254)
    from_name: str = Field(default="", max_length=200)
    to: str = Field(default="", max_length=254)
    subject: str = Field(default="", max_length=500)
    body: str = Field(default="", max_length=50_000)
    received_at: datetime | None = None
    thread_id: str | None = Field(default=None, max_length=128)


class Decision(BaseModel):
    decisions: dict[str, bool] = Field(description='Per action id, e.g. {"A1": true, "A2": false}')
    approver: str = Field(min_length=1, max_length=120)


def _verify_webhook(settings: Settings, raw: bytes, signature: str | None, token: str | None) -> None:
    secret = settings.webhook_secret.get_secret_value()
    if not secret:
        if settings.is_dev:
            return
        raise HTTPException(503, "webhook secret not configured")
    if signature:
        expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected, signature.strip()):
            return
    if token and hmac.compare_digest(token.encode(), secret.encode()):
        return
    raise HTTPException(401, "invalid webhook signature")


def create_app(settings: Settings | None = None, service: AgentService | None = None) -> FastAPI:
    settings = settings or get_settings()
    state: dict[str, AgentService] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if not settings.is_dev and not settings.api_token.get_secret_value():
            log.warning("SMB_API_TOKEN is not set: run and approval endpoints will refuse every request")
        state["svc"] = service or AgentService(settings)
        yield

    app = FastAPI(title="smb-agent-evals", version=__version__, lifespan=lifespan)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
        )

    def svc() -> AgentService:
        return state["svc"]

    def require_token(authorization: Annotated[str | None, Header()] = None) -> None:
        expected = settings.api_token.get_secret_value()
        if not expected:
            if settings.is_dev:
                return
            raise HTTPException(503, "API token not configured")
        given = (authorization or "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given.encode(), expected.encode()):
            raise HTTPException(401, "invalid or missing bearer token")

    Svc = Annotated[AgentService, Depends(svc)]
    auth = [Depends(require_token)]

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"ok": True, "version": __version__}

    @app.post("/webhooks/inbound-email")
    async def inbound_email(
        request: Request,
        service: Svc,
        x_signature: Annotated[str | None, Header()] = None,
        x_webhook_token: Annotated[str | None, Header()] = None,
    ) -> dict[str, Any]:
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            raise HTTPException(413, "payload too large")
        _verify_webhook(settings, raw, x_signature, x_webhook_token)
        payload = InboundEmail.model_validate_json(raw or b"{}")
        if payload.message_id and not payload.body:
            message_id = payload.message_id
        else:
            if not payload.sender or not payload.body:
                raise HTTPException(422, "provide message_id, or from + body")
            mid = payload.message_id or f"W-{uuid.uuid4().hex[:12]}"
            email = EmailMessage(
                id=mid,
                thread_id=payload.thread_id or mid,
                sender=payload.sender,
                sender_name=payload.from_name,
                to=payload.to or settings.company_email,
                subject=payload.subject,
                body=payload.body,
                received_at=payload.received_at or settings.current_time(),
            )
            try:
                message_id = service.ingest_email(email)
            except RuntimeError as exc:
                raise HTTPException(501, str(exc)) from exc
        run = await service.start(message_id)
        return run.snapshot()

    @app.get("/runs", dependencies=auth)
    def list_runs(service: Svc) -> list[dict[str, Any]]:
        return [r.snapshot() for r in reversed(list(service.runs.values()))]

    @app.get("/runs/{run_id}", dependencies=auth)
    def get_run(run_id: str, service: Svc) -> dict[str, Any]:
        run = service.runs.get(run_id)
        if run is None:
            raise HTTPException(404, "unknown run")
        return run.snapshot(full=True)

    @app.post("/runs/{run_id}/approvals", dependencies=auth)
    async def decide(run_id: str, body: Decision, service: Svc) -> dict[str, Any]:
        if run_id not in service.runs:
            raise HTTPException(404, "unknown run")
        try:
            run = await service.decide(run_id, body.decisions, body.approver)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return run.snapshot(full=True)

    @app.get("/inbox", dependencies=auth)
    async def inbox(service: Svc) -> dict[str, Any]:
        async with service.gateway() as gw:
            res = await gw.call("list_unread", {"limit": 50})
        if not res.ok:
            raise HTTPException(502, res.error or "mailbox error")
        payload: dict[str, Any] = res.payload
        return payload

    @app.post("/inbox/{message_id}/process", dependencies=auth)
    async def process(message_id: str, service: Svc) -> dict[str, Any]:
        run = await service.start(message_id)
        return run.snapshot(full=True)

    @app.get("/quotes/{quote_id}.pdf", dependencies=auth)
    def quote_pdf(quote_id: str, service: Svc) -> FileResponse:
        if service.store is None:
            raise HTTPException(501, "quotes are served by the remote MCP backend")
        quote = service.store.get_quote(quote_id)
        if quote is None:
            raise HTTPException(404, "unknown quote")
        return FileResponse(Path(quote["pdf_path"]), media_type="application/pdf", filename=f"{quote_id}.pdf")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def ui() -> str:
        return resources.files("smb_agent.api").joinpath("static/index.html").read_text("utf-8")

    return app
