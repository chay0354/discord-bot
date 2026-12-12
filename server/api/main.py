from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import app_state
import crm_admin
from api.auth import require_admin_key
from game_control import (
    delete_user as game_delete_user,
    export_backup,
    get_audit_logs,
    get_game_history,
    get_game_status,
    get_leaderboards,
    get_subscriptions,
    get_tickers,
    get_users,
    get_votes,
    run_action,
)

CRM_DIST = Path(__file__).resolve().parents[2] / "crm" / "dist"

app = FastAPI(title="Meme Stock Game API", version="1.0.0")

_origins = os.getenv(
    "CRM_CORS_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173",
)
allow_origins = [o.strip() for o in _origins.split(",") if o.strip()]
allow_all = os.getenv("CRM_CORS_ALLOW_ALL", "").lower() in {"1", "true", "yes"}

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if allow_all else allow_origins,
    allow_origin_regex=None,
    allow_credentials=not allow_all,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ActionBody(BaseModel):
    actor_id: int | None = None


class DeleteUserBody(BaseModel):
    reason: str
    confirm_discord_id: str


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/stripe/webhook")
async def stripe_webhook(request: Request) -> dict[str, Any]:
    """Stripe endpoint when CRM API shares Railway PORT (no second listener).

    Process even if Discord ``on_ready`` has not fired yet: the subscription is
    written to the DB immediately, and PLAYER is granted on the next reconcile
    (or as soon as the member cache is available). Returning 503 here was the
    demo failure mode — Stripe retried during deploy and the user stayed NPC.
    """
    from cogs.billing import BillingCog

    bot = app_state.bot
    cog = bot.get_cog("BillingCog") if bot else None
    if not isinstance(cog, BillingCog):
        raise HTTPException(status_code=503, detail="Billing cog is not loaded")
    try:
        return await cog.process_stripe_webhook_payload(
            await request.body(),
            request.headers.get("Stripe-Signature"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/meta")
def meta(_: None = Depends(require_admin_key)) -> dict[str, Any]:
    from config import CATEGORY_TITLES, CATEGORIES, TICKER_LIMIT_PER_CATEGORY

    return {
        "categories": CATEGORIES,
        "category_titles": CATEGORY_TITLES,
        "ticker_limit": TICKER_LIMIT_PER_CATEGORY,
    }


@app.get("/api/game/status")
def game_status(_: None = Depends(require_admin_key)) -> dict[str, Any]:
    try:
        return get_game_status()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/game/tickers")
def game_tickers(_: None = Depends(require_admin_key)) -> dict[str, Any]:
    try:
        return get_tickers()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/game/votes")
def game_votes(_: None = Depends(require_admin_key)) -> dict[str, Any]:
    try:
        return get_votes()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/game/leaderboards")
def game_leaderboards(_: None = Depends(require_admin_key)) -> dict[str, Any]:
    try:
        return get_leaderboards()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/game/history")
def game_history(limit: int = 20, _: None = Depends(require_admin_key)) -> list[dict[str, Any]]:
    try:
        return get_game_history(limit=min(limit, 50))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/game/audit")
def game_audit(limit: int = 50, _: None = Depends(require_admin_key)) -> list[dict[str, Any]]:
    try:
        return get_audit_logs(limit=min(limit, 200))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/subscriptions")
def subscriptions(limit: int = 100, _: None = Depends(require_admin_key)) -> list[dict[str, Any]]:
    try:
        return get_subscriptions(limit=min(limit, 500))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/users")
def users(limit: int = 200, _: None = Depends(require_admin_key)) -> list[dict[str, Any]]:
    try:
        return get_users(limit=min(limit, 500))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/users/{discord_id}/delete")
async def delete_user(
    discord_id: int,
    body: DeleteUserBody,
    _: None = Depends(require_admin_key),
) -> dict[str, Any]:
    if body.confirm_discord_id.strip() != str(discord_id):
        raise HTTPException(status_code=400, detail="Type the member's Discord ID to confirm.")
    try:
        return await game_delete_user(discord_id, body.reason)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class ReasonBody(BaseModel):
    reason: str


class GrantBody(BaseModel):
    member: str
    reason: str
    until: str | None = None
    days: int | None = None


class MessageBody(BaseModel):
    message: str


def _crm_call(fn, *args):
    try:
        return fn(*args)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/crm/dashboard")
def crm_dashboard(_: None = Depends(require_admin_key)) -> dict[str, Any]:
    return _crm_call(crm_admin.dashboard)


@app.get("/api/crm/members")
def crm_members(_: None = Depends(require_admin_key)) -> list[dict[str, Any]]:
    return _crm_call(crm_admin.list_members)


@app.get("/api/crm/subscriptions")
def crm_subscriptions(_: None = Depends(require_admin_key)) -> list[dict[str, Any]]:
    return _crm_call(crm_admin.list_subscriptions)


@app.get("/api/crm/payments")
def crm_payments(
    start: str | None = None,
    end: str | None = None,
    _: None = Depends(require_admin_key),
) -> list[dict[str, Any]]:
    return _crm_call(crm_admin.list_payments, start, end)


@app.get("/api/crm/members/{discord_id}")
def crm_member(discord_id: int, _: None = Depends(require_admin_key)) -> dict[str, Any]:
    try:
        return crm_admin.member_detail(discord_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/crm/members/{discord_id}/message")
async def crm_member_message(
    discord_id: int,
    body: MessageBody,
    _: None = Depends(require_admin_key),
) -> dict[str, Any]:
    try:
        return await crm_admin.send_member_message(discord_id, body.message)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/crm/subscriptions/grant")
async def crm_grant_subscription(body: GrantBody, _: None = Depends(require_admin_key)) -> dict[str, Any]:
    try:
        return await crm_admin.grant_subscription(body.member, body.reason, body.until, body.days)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/crm/subscriptions/{discord_id}/cancel")
async def crm_cancel_subscription(
    discord_id: int,
    body: ReasonBody,
    _: None = Depends(require_admin_key),
) -> dict[str, Any]:
    try:
        return await crm_admin.cancel_subscription(discord_id, body.reason)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/crm/reports/{kind}")
def crm_report(
    kind: str,
    format: str = "xlsx",
    start: str | None = None,
    end: str | None = None,
    _: None = Depends(require_admin_key),
) -> Response:
    data, filename, media_type = _crm_call(crm_admin.build_report, kind, format, start, end)
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/backup")
def backup(_: None = Depends(require_admin_key)) -> dict[str, Any]:
    try:
        return export_backup()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/game/actions/{action}")
async def game_action(
    action: str,
    body: ActionBody | None = None,
    _: None = Depends(require_admin_key),
) -> dict[str, Any]:
    try:
        return await run_action(action, actor_id=(body.actor_id if body else None))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _mount_crm_static() -> None:
    if not CRM_DIST.is_dir():
        return
    assets = CRM_DIST / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="crm-assets")

    @app.get("/")
    def crm_index() -> FileResponse:
        return FileResponse(CRM_DIST / "index.html")

    @app.get("/{full_path:path}")
    def crm_spa(full_path: str) -> FileResponse:
        if full_path.startswith("api"):
            raise HTTPException(status_code=404)
        candidate = CRM_DIST / full_path
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(CRM_DIST / "index.html")


if os.getenv("SERVE_CRM", "false").lower() in {"1", "true", "yes"}:
    _mount_crm_static()
