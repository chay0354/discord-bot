"""CRM back office: members, subscriptions, payments and downloadable reports.

Everything is keyed by Discord ID behind the scenes; the CRM shows usernames.
"""
from __future__ import annotations

import asyncio
import io
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import app_state
import database
from services import stripe_client

PAID_STATUSES = set(database.PAID_MEMBER_STATUSES)
ENDED_STATUSES = {"canceled", "incomplete_expired"}
MANUAL_GRANT_EVENT = "crm_manual_grant"
MAX_ROWS = 5000


# --- helpers -------------------------------------------------------------

def _parse_day(value: str | None, *, end: bool = False) -> datetime | None:
    if not value:
        return None
    day = date.fromisoformat(value[:10])
    return datetime.combine(day, time.max if end else time.min, tzinfo=timezone.utc)


def _in_range(iso: str | None, start: datetime | None, end: datetime | None) -> bool:
    if not start and not end:
        return True
    if not iso:
        return False
    try:
        moment = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if start and moment < start:
        return False
    if end and moment > end:
        return False
    return True


def _discord_names(ids: set[int]) -> dict[int, str]:
    """Names from the live Discord member cache, for members with no CRM profile."""
    bot = app_state.bot
    names: dict[int, str] = {}
    if not bot or not app_state.bot_ready:
        return names
    for guild in bot.guilds:
        for discord_id in ids:
            if discord_id in names:
                continue
            member = guild.get_member(discord_id)
            if member:
                names[discord_id] = member.name
    return names


def _fill_names(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows whose profile has no username get the member's current Discord name."""
    missing = {int(r["discord_id"]) for r in rows if r.get("discord_id") and not r.get("username")}
    if missing:
        names = _discord_names(missing)
        for r in rows:
            if r.get("discord_id") and not r.get("username"):
                r["username"] = names.get(int(r["discord_id"]), "")
    return rows


def _all_users() -> list[dict[str, Any]]:
    return database._select(
        "users",
        "?select=discord_id,username,full_name,email,phone,marketing_consent,created_at,updated_at"
        f"&order=created_at.desc&limit={MAX_ROWS}",
    )


def _all_subscriptions() -> list[dict[str, Any]]:
    return database._select("subscriptions", f"?select=*&order=updated_at.desc&limit={MAX_ROWS}")


def is_complimentary(sub: dict[str, Any] | None) -> bool:
    """Access granted from the CRM rather than paid through Stripe."""
    return bool(sub) and not sub.get("stripe_subscription_id") and sub.get("status") in PAID_STATUSES


def _subscription_kind(sub: dict[str, Any] | None) -> str:
    if not sub:
        return "none"
    status = str(sub.get("status") or "")
    if status not in PAID_STATUSES:
        return "ended"
    return "complimentary" if is_complimentary(sub) else "paid"


def _id(value: Any) -> str:
    # Discord IDs exceed JavaScript's safe integer range, so they travel as strings.
    return str(value) if value is not None else ""


# --- reads -----------------------------------------------------------------

def list_members() -> list[dict[str, Any]]:
    users = _all_users()
    subs = {int(s["discord_id"]): s for s in _all_subscriptions() if s.get("discord_id")}
    rows = []
    for user in users:
        discord_id = int(user["discord_id"])
        sub = subs.get(discord_id)
        rows.append({
            **user,
            "discord_id": _id(discord_id),
            "username": user.get("username") or "",
            "subscription_status": (sub or {}).get("status") or "",
            "subscription_kind": _subscription_kind(sub),
        })
    return _fill_names(rows)


def list_subscriptions() -> list[dict[str, Any]]:
    subs = _all_subscriptions()
    users = {int(u["discord_id"]): u for u in _all_users()}
    rows = []
    for sub in subs:
        if not sub.get("discord_id"):
            continue
        discord_id = int(sub["discord_id"])
        user = users.get(discord_id, {})
        rows.append({
            **sub,
            "discord_id": _id(discord_id),
            "username": user.get("username") or "",
            "full_name": user.get("full_name") or "",
            "email": user.get("email") or "",
            "kind": _subscription_kind(sub),
            "is_active": sub.get("status") in PAID_STATUSES,
        })
    return _fill_names(rows)


def list_payments(start: str | None = None, end: str | None = None) -> list[dict[str, Any]]:
    start_dt, end_dt = _parse_day(start), _parse_day(end, end=True)
    query = (
        "?select=id,type,discord_id,received_at,"
        "invoice_id:payload->data->object->>id,"
        "amount_paid:payload->data->object->>amount_paid,"
        "amount_due:payload->data->object->>amount_due,"
        "currency:payload->data->object->>currency,"
        "customer_email:payload->data->object->>customer_email,"
        "billing_reason:payload->data->object->>billing_reason"
        "&type=in.(invoice.payment_succeeded,invoice.payment_failed)"
        f"&order=received_at.desc&limit={MAX_ROWS}"
    )
    if start_dt:
        query += f"&received_at=gte.{database._eq(start_dt.isoformat())}"
    if end_dt:
        query += f"&received_at=lte.{database._eq(end_dt.isoformat())}"
    events = database._select("stripe_events", query)
    users = {int(u["discord_id"]): u for u in _all_users()}
    seen: set[tuple[str, str]] = set()
    rows = []
    for event in events:
        succeeded = event.get("type") == "invoice.payment_succeeded"
        invoice_id = event.get("invoice_id") or event.get("id")
        # Stripe can send the same invoice outcome more than once.
        key = (str(invoice_id), str(event.get("type")))
        if key in seen:
            continue
        seen.add(key)
        cents = event.get("amount_paid") if succeeded else event.get("amount_due")
        try:
            amount = int(cents or 0) / 100
        except (TypeError, ValueError):
            amount = 0.0
        discord_id = int(event["discord_id"]) if event.get("discord_id") else None
        user = users.get(discord_id, {}) if discord_id else {}
        rows.append({
            "invoice_id": invoice_id,
            "date": event.get("received_at"),
            "discord_id": _id(discord_id),
            "username": user.get("username") or "",
            "email": user.get("email") or event.get("customer_email") or "",
            "status": "succeeded" if succeeded else "failed",
            "amount": amount,
            "currency": str(event.get("currency") or "usd").upper(),
            "reason": event.get("billing_reason") or "",
        })
    return _fill_names(rows)


def dashboard() -> dict[str, Any]:
    members = list_members()
    subs = list_subscriptions()
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()
    month_ago = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
    payments_30 = list_payments(start=month_ago)
    payments_7 = [p for p in payments_30 if str(p["date"])[:10] >= week_ago]
    return {
        "registered_accounts": len(members),
        "paid_members": sum(1 for s in subs if s["kind"] == "paid"),
        "complimentary_members": sum(1 for s in subs if s["kind"] == "complimentary"),
        "ended_subscriptions": sum(1 for s in subs if s["kind"] == "ended"),
        "new_accounts_7d": sum(1 for m in members if str(m.get("created_at") or "")[:10] >= week_ago),
        "revenue_7d": round(sum(p["amount"] for p in payments_7 if p["status"] == "succeeded"), 2),
        "revenue_30d": round(sum(p["amount"] for p in payments_30 if p["status"] == "succeeded"), 2),
        "failed_payments_7d": sum(1 for p in payments_7 if p["status"] == "failed"),
        "bot_connected": bool(app_state.bot and app_state.bot_ready),
    }


# --- writes ----------------------------------------------------------------

def _billing_cog():
    bot = app_state.bot
    return bot.get_cog("BillingCog") if bot and app_state.bot_ready else None


def _clean_reason(reason: str) -> str:
    reason = (reason or "").strip()
    if not 3 <= len(reason) <= 500:
        raise ValueError("Add a reason between 3 and 500 characters.")
    return reason


def _guild_id_or_none() -> int | None:
    try:
        from game_control import _guild_id

        return _guild_id()
    except Exception:
        return None


async def cancel_subscription(discord_id: int, reason: str) -> dict[str, Any]:
    """End a membership now: cancel in Stripe, mark it ended, take PLAYER away.

    The website account and CRM profile stay; use delete user to remove those.
    """
    reason = _clean_reason(reason)
    sub = database.get_subscription(discord_id)
    if not sub or sub.get("status") in ENDED_STATUSES:
        raise ValueError("This member has no active subscription.")
    canceled_in_stripe = None
    sub_id = sub.get("stripe_subscription_id")
    if sub_id:
        current = await asyncio.to_thread(stripe_client.retrieve_subscription, str(sub_id))
        if current and current.get("status") not in ENDED_STATUSES:
            await asyncio.to_thread(stripe_client.cancel_subscription, str(sub_id))
            canceled_in_stripe = str(sub_id)
    database.upsert_subscription(
        discord_id,
        status="canceled",
        canceled_at=database.utc_now_iso(),
        last_event_type="crm_subscription_canceled",
    )
    role_removed = False
    billing = _billing_cog()
    if billing is not None:
        role_removed = await billing._set_player_role(discord_id, False, reason="crm_subscription_canceled")
    result = {
        "ok": True,
        "discord_id": _id(discord_id),
        "canceled_in_stripe": canceled_in_stripe,
        "player_role_removed": role_removed,
    }
    database.log_event(_guild_id_or_none(), "crm_subscription_canceled", {**result, "reason": reason})
    return result


def _find_member(identifier: str) -> tuple[int, str]:
    value = (identifier or "").strip().lstrip("@")
    if not value:
        raise ValueError("Enter a username or Discord ID.")
    if value.isdigit() and len(value) >= 15:
        user = database.get_user(int(value))
        name = (user or {}).get("username") or _discord_names({int(value)}).get(int(value)) or ""
        if not user and not name:
            raise ValueError("No member with that Discord ID.")
        return int(value), name
    rows = database._select(
        "users",
        f"?select=discord_id,username&username=ilike.{database._eq(value)}&limit=2",
    )
    if len(rows) == 1:
        return int(rows[0]["discord_id"]), rows[0].get("username") or value
    bot = app_state.bot
    if bot and app_state.bot_ready:
        for guild in bot.guilds:
            member = guild.get_member_named(value)
            if member:
                return member.id, member.name
    if len(rows) > 1:
        raise ValueError("More than one member has that username; use the Discord ID.")
    raise ValueError(f"No member named {value}. They must join the Discord server first.")


async def grant_subscription(
    identifier: str,
    reason: str,
    until: str | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    """Give a member complimentary access (no Stripe charge).

    ``days`` adds that many days; on a member who already has complimentary access
    it extends the current end date. ``until`` sets an end date instead. With
    neither, access has no end date.
    """
    reason = _clean_reason(reason)
    discord_id, username = _find_member(identifier)
    current = database.get_subscription(discord_id)
    extending = is_complimentary(current)
    if current and current.get("status") in PAID_STATUSES and not extending:
        raise ValueError(
            f"{username or discord_id} already pays through Stripe. Cancel that subscription first."
        )
    now = datetime.now(timezone.utc)
    period_end = None
    if days is not None:
        if not 1 <= int(days) <= 365:
            raise ValueError("Days must be between 1 and 365.")
        start = now
        if extending and current.get("current_period_end"):
            try:
                existing = datetime.fromisoformat(str(current["current_period_end"]).replace("Z", "+00:00"))
                start = max(now, existing)
            except ValueError:
                pass
        period_end = (start + timedelta(days=int(days))).isoformat()
    elif until:
        end = _parse_day(until, end=True)
        if end and end <= now:
            raise ValueError("The end date must be in the future.")
        period_end = end.isoformat() if end else None
    if username and not database.get_user(discord_id):
        database.upsert_user(discord_id, username)
    database._request(
        "POST",
        "subscriptions",
        query="?on_conflict=discord_id",
        json_body={
            "discord_id": discord_id,
            "status": "active",
            "payment_status": "complimentary",
            # A grant has no Stripe subscription; clear any old one so the Stripe
            # clean-up job does not end it.
            "stripe_subscription_id": None,
            "current_period_end": period_end,
            "canceled_at": None,
            "last_event_type": MANUAL_GRANT_EVENT,
            "updated_at": database.utc_now_iso(),
        },
        headers={"Prefer": "resolution=merge-duplicates"},
    )
    role_granted = False
    billing = _billing_cog()
    if billing is not None:
        role_granted = await billing._set_player_role(discord_id, True, reason=MANUAL_GRANT_EVENT)
    result = {
        "ok": True,
        "discord_id": _id(discord_id),
        "username": username,
        "until": period_end,
        "days": days,
        "extended": extending,
        "player_role_granted": role_granted,
    }
    database.log_event(_guild_id_or_none(), MANUAL_GRANT_EVENT, {**result, "reason": reason})
    return result


def expired_complimentary_ids(now: datetime | None = None) -> list[int]:
    now = now or datetime.now(timezone.utc)
    rows = database._select(
        "subscriptions",
        "?select=discord_id,status,stripe_subscription_id,current_period_end"
        "&stripe_subscription_id=is.null&payment_status=eq.complimentary&current_period_end=not.is.null"
        f"&status=in.({','.join(sorted(PAID_STATUSES))})&limit=500",
    )
    return [int(r["discord_id"]) for r in rows if not _in_range(r.get("current_period_end"), now, None)]


def member_detail(discord_id: int) -> dict[str, Any]:
    """One member: profile, subscription, access history and payments."""
    user = database._single(
        "users",
        "?select=discord_id,username,full_name,email,phone,marketing_consent,created_at,updated_at"
        f"&discord_id=eq.{int(discord_id)}&limit=1",
    )
    sub = database.get_subscription(discord_id)
    if not user and not sub:
        raise ValueError("No member with that Discord ID.")
    username = (user or {}).get("username") or _discord_names({int(discord_id)}).get(int(discord_id)) or ""
    history = database._select(
        "audit_logs",
        "?select=id,event_type,details,created_at"
        f"&details->>discord_id=eq.{int(discord_id)}"
        "&event_type=in.(crm_manual_grant,crm_subscription_canceled,crm_grant_expired,crm_user_deleted,"
        "crm_message_sent,player_role_granted,player_role_removed,stripe_subscription_missing,renewal_grace_ended)"
        "&order=created_at.desc&limit=100",
    )
    payments = [p for p in list_payments() if p["discord_id"] == str(discord_id)]
    in_server = bool(_discord_names({int(discord_id)}))
    return {
        "discord_id": _id(discord_id),
        "username": username,
        "profile": {**(user or {}), "discord_id": _id(discord_id)} if user else None,
        "subscription": {
            **sub,
            "discord_id": _id(discord_id),
            "kind": _subscription_kind(sub),
            "is_active": sub.get("status") in PAID_STATUSES,
        } if sub else None,
        "history": [
            {
                "id": h.get("id"),
                "event_type": h.get("event_type"),
                "created_at": h.get("created_at"),
                "reason": ((h.get("details") or {}).get("reason") if isinstance(h.get("details"), dict) else None),
                "until": ((h.get("details") or {}).get("until") if isinstance(h.get("details"), dict) else None),
            }
            for h in history
        ],
        "payments": payments,
        "in_discord_server": in_server if app_state.bot_ready else None,
    }


async def send_member_message(discord_id: int, message: str) -> dict[str, Any]:
    """Private Discord message from the bot to one member."""
    message = (message or "").strip()
    if not 1 <= len(message) <= 1000:
        raise ValueError("The message must be 1 to 1000 characters.")
    billing = _billing_cog()
    if billing is None:
        raise RuntimeError("The Discord bot is not connected right now.")
    delivered = await billing._dm_user(discord_id, message)
    database.log_event(
        _guild_id_or_none(),
        "crm_message_sent",
        {"discord_id": _id(discord_id), "delivered": delivered, "length": len(message)},
    )
    if not delivered:
        raise ValueError("Discord did not deliver it: the member blocks DMs from server members or left the server.")
    return {"ok": True, "delivered": True}


# --- reports -----------------------------------------------------------------

REPORTS: dict[str, dict[str, Any]] = {
    "subscriptions": {
        "title": "Subscriptions",
        "date_field": "created_at",
        "columns": [
            ("username", "Username"), ("full_name", "Full name"), ("email", "Email"),
            ("kind", "Type"), ("status", "Status"), ("current_period_end", "Renews / ends"),
            ("created_at", "Started"), ("canceled_at", "Canceled"), ("discord_id", "Discord ID"),
        ],
    },
    "users": {
        "title": "Registered users",
        "date_field": "created_at",
        "columns": [
            ("username", "Username"), ("full_name", "Full name"), ("email", "Email"),
            ("phone", "Phone"), ("marketing_consent", "Marketing consent"),
            ("subscription_kind", "Subscription"), ("created_at", "Registered"), ("discord_id", "Discord ID"),
        ],
    },
    "payments": {
        "title": "Payments",
        "date_field": None,
        "columns": [
            ("date", "Date"), ("username", "Username"), ("email", "Email"), ("status", "Status"),
            ("amount", "Amount"), ("currency", "Currency"), ("reason", "Reason"), ("invoice_id", "Invoice"),
        ],
    },
}


def report_rows(kind: str, start: str | None, end: str | None) -> list[dict[str, Any]]:
    if kind == "payments":
        return list_payments(start, end)
    rows = list_subscriptions() if kind == "subscriptions" else list_members()
    start_dt, end_dt = _parse_day(start), _parse_day(end, end=True)
    field = REPORTS[kind]["date_field"]
    return [r for r in rows if _in_range(r.get(field), start_dt, end_dt)]


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, str) and len(value) >= 19 and value[4] == "-" and value[10] in "T ":
        return value[:16].replace("T", " ")
    return value


def _summary_lines(kind: str, rows: list[dict[str, Any]]) -> list[tuple[str, Any]]:
    lines: list[tuple[str, Any]] = [("Rows", len(rows))]
    if kind == "payments":
        ok = [r for r in rows if r["status"] == "succeeded"]
        lines += [
            ("Successful payments", len(ok)),
            ("Failed payments", len(rows) - len(ok)),
            ("Revenue (USD)", round(sum(r["amount"] for r in ok), 2)),
        ]
    elif kind == "subscriptions":
        for label in ("paid", "complimentary", "ended"):
            lines.append((label.capitalize(), sum(1 for r in rows if r["kind"] == label)))
    else:
        lines.append(("With active subscription", sum(1 for r in rows if r["subscription_kind"] in {"paid", "complimentary"})))
    return lines


def build_report(kind: str, fmt: str, start: str | None, end: str | None) -> tuple[bytes, str, str]:
    if kind not in REPORTS:
        raise ValueError("Unknown report.")
    if fmt not in {"xlsx", "docx"}:
        raise ValueError("Format must be xlsx or docx.")
    spec = REPORTS[kind]
    rows = report_rows(kind, start, end)
    period = f"{start or 'all time'} to {end or 'today'}"
    title = f"{spec['title']} — {period}"
    columns = spec["columns"]
    summary = _summary_lines(kind, rows)
    stamp = f"{start or 'all'}_{end or 'today'}"
    filename = f"{kind}_{stamp}.{fmt}"
    if fmt == "xlsx":
        return _xlsx(title, columns, rows, summary), filename, (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    return _docx(title, columns, rows, summary), filename, (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )


def _xlsx(title: str, columns, rows, summary) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append([label for _, label in columns])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F2430")
    for row in rows:
        ws.append([_cell(row.get(key)) for key, _ in columns])
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for index, (key, label) in enumerate(columns, start=1):
        width = max([len(label)] + [len(str(_cell(r.get(key)))) for r in rows[:500]])
        ws.column_dimensions[get_column_letter(index)].width = min(max(width + 2, 10), 45)

    info = wb.create_sheet("Summary")
    info.append([title])
    info["A1"].font = Font(bold=True, size=13)
    info.append([f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC"])
    info.append([])
    for label, value in summary:
        info.append([label, value])
    info.column_dimensions["A"].width = 32
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _docx(title: str, columns, rows, summary) -> bytes:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Pt

    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    doc.add_heading(title, level=1)
    doc.add_paragraph(f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC")
    for label, value in summary:
        doc.add_paragraph(f"{label}: {value}", style="List Bullet")
    if not rows:
        doc.add_paragraph("No records in this period.")
    else:
        table = doc.add_table(rows=1, cols=len(columns))
        table.style = "Light Grid Accent 1"
        for cell, (_, label) in zip(table.rows[0].cells, columns):
            cell.text = label
        for row in rows:
            cells = table.add_row().cells
            for cell, (key, _) in zip(cells, columns):
                cell.text = str(_cell(row.get(key)))
        for table_row in table.rows:
            for cell in table_row.cells:
                for paragraph in cell.paragraphs:
                    for run in paragraph.runs:
                        run.font.size = Pt(8)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
