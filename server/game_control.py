from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import discord

import app_state
import database
from config import CATEGORY_TITLES, CATEGORIES, TICKER_LIMIT_PER_CATEGORY
from cogs.scheduler import SchedulerCog
from services import site_bridge, stripe_client
from services.finnhub_client import format_quote, quote_and_names_for_symbols


def _guild_id() -> int:
    raw = os.getenv("DISCORD_GUILD_ID", "").strip()
    if raw:
        return int(raw)
    bot = app_state.bot
    if bot and app_state.bot_ready and bot.guilds:
        return bot.guilds[0].id
    raise RuntimeError(
        "DISCORD_GUILD_ID is not set and the bot is not connected to a guild yet"
    )


def _guild() -> discord.Guild:
    bot = app_state.bot
    if not bot or not app_state.bot_ready:
        raise RuntimeError("Discord bot is not connected")
    gid = _guild_id()
    guild = bot.get_guild(gid)
    if not guild:
        raise RuntimeError(f"Bot is not in guild {gid}")
    return guild


def _find_scheduler_cog(bot: discord.Client) -> SchedulerCog | None:
    """Return the loaded scheduler cog without isinstance (avoids duplicate-class imports)."""
    cog = bot.get_cog("SchedulerCog")
    if cog is not None:
        return cog  # type: ignore[return-value]
    for loaded in bot.cogs.values():
        if type(loaded).__name__ == "SchedulerCog":
            return loaded  # type: ignore[return-value]
    return None


async def _scheduler() -> SchedulerCog:
    bot = app_state.bot
    if not bot:
        raise RuntimeError("Discord bot is not connected")
    if not app_state.bot_ready:
        raise RuntimeError("Discord bot is still starting; try again in a few seconds.")
    cog = _find_scheduler_cog(bot)
    if cog is not None:
        return cog
    raise RuntimeError(
        "SchedulerCog is not loaded. Check deploy logs for "
        "'[bot] Failed cogs.scheduler' and redeploy the bot."
    )


async def run_action(
    action: str,
    *,
    actor_id: int | None = None,
    guild: discord.Guild | None = None,
) -> dict[str, Any]:
    target = guild if guild is not None else _guild()
    scheduler = await _scheduler()
    week_key = database.week_key_for()

    if action in ("start_pre_vote", "start_pre_voting"):
        # Close whatever game is actually live so winners are tallied and the
        # WINNER role is granted BEFORE we wipe and restart. The open voting
        # cycle is authoritative — using the calendar week here would miss a
        # vote stage opened on a different week (manual/weekend starts) and
        # silently skip winner computation.
        ended_week = database.open_voting_week_key(target.id)
        if ended_week:
            close_report = await scheduler._friday_close_one_guild(target)
            if close_report.any_failed:
                raise RuntimeError("Closing the previous game had failures. Review #mod before restarting it.")
        selection_week = await scheduler._restart_pre_voting_one_guild(
            target, actor_id=actor_id, manual=True
        )
        database.log_event(
            target.id,
            "start_pre_vote",
            {
                "ended_week": ended_week,
                "pre_vote_week": selection_week,
                "actor_id": actor_id,
                "manual": True,
            },
        )
        if ended_week:
            message = (
                f"Ended the live vote for {ended_week} (winners tallied and WINNER "
                f"roles granted). Pre-vote opened for {selection_week} (timer starts now)."
            )
        else:
            message = f"Pre-vote opened for {selection_week} (timer starts now)."
        return {"ok": True, "message": message}

    if action in ("start_vote", "start_voting", "end_pre_start_voting"):
        updated, counts = await scheduler._monday_open_one_guild(target, manual=True)
        if updated != 3:
            raise RuntimeError(f"Voting opened in only {updated}/3 channels. Review #mod.")
        database.log_event(
            target.id,
            "start_vote",
            {"updated": updated, "counts": counts, "actor_id": actor_id},
        )
        return {
            "ok": True,
            "message": "Vote stage started.",
            "updated": updated,
            "counts": counts,
        }

    if action == "close_early":
        if not database.open_voting_week_key(target.id):
            raise ValueError("No live vote is open, so there is no 24h window to end.")
        await scheduler._tuesday_early_close_one_guild(target)
        database.log_event(target.id, "close_early", {"actor_id": actor_id})
        return {"ok": True, "message": "Early window closed."}

    if action == "end_competition":
        if not database.open_voting_week_key(target.id):
            raise ValueError("No live vote is open. Use Start vote first.")
        close_report = await scheduler._friday_close_one_guild(target)
        if close_report.any_failed:
            raise RuntimeError("Game close had failed steps. Review #mod; do not restart until resolved.")
        database.log_event(target.id, "end_competition", {"actor_id": actor_id})
        return {"ok": True, "message": "Vote stage ended."}

    if action == "end_winner_now":
        # Same path as the weekly expiry: remove WINNER, DM the member, and start any
        # saved PLAYER subscription (Stripe charges now; PLAYER follows the paid invoice).
        ended = await scheduler._expire_winners(target, end_eligibility_week=True)
        database.log_event(target.id, "end_winner_now", {"actor_id": actor_id, "removed": ended})
        if not ended:
            return {"ok": True, "message": "No active WINNER roles to end."}
        return {
            "ok": True,
            "message": (
                f"Ended WINNER for {ended} member(s). Saved PLAYER subscriptions are charged now; "
                "PLAYER is added when the payment succeeds."
            ),
        }

    if action in ("reset_winner_grants", "reset_winner"):
        revoked_ids = database.revoke_all_active_winner_grants(target.id)
        roles_removed = await scheduler._sync_winner_roles(
            target,
            reason="Manual admin reset of WINNER grants",
            announce=True,
            dm_on_remove=False,
            log_reason="manual_reset",
        )
        database.log_event(
            target.id,
            "reset_winner_grants",
            {
                "actor_id": actor_id,
                "grants_revoked": len(revoked_ids),
                "roles_removed": roles_removed,
                "user_ids": revoked_ids,
            },
        )
        if roles_removed == 0 and not revoked_ids:
            return {
                "ok": True,
                "message": "No active WINNER grants and no Discord WINNER roles to reset.",
            }
        if roles_removed == 0:
            return {
                "ok": True,
                "message": (
                    f"Revoked {len(revoked_ids)} active grant(s) in the database, "
                    "but no Discord WINNER roles were found."
                ),
            }
        return {
            "ok": True,
            "message": (
                f"Removed WINNER from {roles_removed} member(s)"
                + (
                    f" and revoked {len(revoked_ids)} active grant(s) in the database."
                    if revoked_ids
                    else " (database grants were already cleared)."
                )
                + " Normal expiry is one week from award until the next Friday close."
            ),
        }

    if action in ("toggle_auto_mode", "set_auto_mode", "auto_mode"):
        current = database.get_auto_mode(target.id)
        new_state = not current
        database.set_auto_mode(target.id, new_state)
        database.log_event(
            target.id,
            "auto_mode_changed",
            {"actor_id": actor_id, "auto_mode": new_state},
        )
        if new_state:
            return {
                "ok": True,
                "auto_mode": True,
                "message": (
                    "Switched to AUTO mode. The game now runs on the schedule: "
                    "Monday 9 AM ET open, Tuesday 9 AM ET early-window close, Friday 4 PM ET close."
                ),
            }
        return {
            "ok": True,
            "auto_mode": False,
            "message": (
                "Switched to MANUAL mode. Scheduled automation is paused — use the "
                "buttons. Start pre-vote / Start vote anchor the 24h window to the "
                "moment you press them."
            ),
        }

    raise ValueError(f"Unknown action: {action}")


def get_game_status() -> dict[str, Any]:
    gid = _guild_id()
    week_key = database.week_key_for()
    selection_week = database.ticker_selection_week_key_for_guild(gid)
    cycle = database.ensure_cycle(gid, week_key)
    tickers = database.list_tickers(gid, week_key)
    counts = {cat: len(tickers[cat]) for cat in CATEGORIES}
    vote_totals = {cat: len(database.vote_counts(gid, week_key, cat)) for cat in CATEGORIES}
    winners = database.latest_winners_for_guild(gid)
    return {
        "guild_id": gid,
        "week_key": week_key,
        "selection_week_key": selection_week,
        "cycle": cycle,
        "ticker_counts": counts,
        "ticker_limit": TICKER_LIMIT_PER_CATEGORY,
        "vote_entry_counts": vote_totals,
        "category_titles": CATEGORY_TITLES,
        "latest_winners": winners,
        "bot_connected": app_state.bot_ready,
        "auto_mode": database.get_auto_mode(gid),
    }


def get_tickers() -> dict[str, Any]:
    gid = _guild_id()
    week_key = database.week_key_for()
    rows = database.list_ticker_pick_rows(gid, week_key)
    return {"week_key": week_key, "picks": rows, "by_category": database.list_tickers(gid, week_key)}


def get_votes() -> dict[str, Any]:
    gid = _guild_id()
    week_key = database.week_key_for()
    return {
        "week_key": week_key,
        "counts": {
            cat: [{"ticker": t, "votes": c} for t, c in database.vote_counts(gid, week_key, cat)]
            for cat in CATEGORIES
        },
    }


def get_leaderboards() -> dict[str, Any]:
    gid = _guild_id()
    week_key = database.week_key_for()
    out: dict[str, list[dict[str, Any]]] = {}
    all_syms: list[str] = []
    for cat in CATEGORIES:
        all_syms.extend(t for t, _ in database.vote_counts(gid, week_key, cat))
    quotes, names = quote_and_names_for_symbols(all_syms)
    for cat in CATEGORIES:
        rows = []
        for rank, (ticker, total) in enumerate(database.vote_counts(gid, week_key, cat), start=1):
            rows.append(
                {
                    "rank": rank,
                    "ticker": ticker,
                    "votes": total,
                    "name": names.get(ticker, ""),
                    "quote": format_quote(ticker, quotes.get(ticker)),
                }
            )
        out[cat] = rows
    return {"week_key": week_key, "leaderboards": out, "category_titles": CATEGORY_TITLES}


def _parse_audit_details(details: Any) -> dict[str, Any]:
    if details is None:
        return {}
    if isinstance(details, str):
        try:
            parsed = json.loads(details)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return dict(details) if isinstance(details, dict) else {}


def _backfill_completed_games_from_audit(guild_id: int) -> None:
    """One-time style recovery when votes were cleared but friday_close audit rows exist."""
    existing = {r["week_key"] for r in database.list_completed_games(guild_id, limit=50)}
    logs = database._select(
        "audit_logs",
        f"?select=created_at,details&guild_id=eq.{guild_id}&event_type=eq.friday_close"
        f"&order=created_at.desc&limit=50",
    )
    for log in logs:
        details = _parse_audit_details(log.get("details"))
        wk = str(details.get("week_key") or "").strip()
        if not wk or wk in existing:
            continue
        raw_winners = details.get("winners") or []
        winner_ids = [int(x) for x in raw_winners] if isinstance(raw_winners, list) else []
        stocks = database.winning_stocks_for_week(guild_id, wk)
        totals = database.vote_totals_for_week(guild_id, wk)
        has_votes = any(totals.get(cat) for cat in CATEGORIES)
        database._request(
            "POST",
            "completed_games",
            query="?on_conflict=guild_id,week_key",
            json_body={
                "guild_id": guild_id,
                "week_key": wk,
                "closed_at": log.get("created_at") or database.utc_now_iso(),
                "winner_ids": winner_ids,
                "winning_stocks": stocks if has_votes else {},
                "vote_totals": totals if has_votes else {},
                "winners": database.winners_payload(winner_ids),
            },
            headers={"Prefer": "resolution=merge-duplicates"},
        )
        existing.add(wk)

    for row in database._select(
        "winners",
        f"?select=week_key,user_id,awarded_at&guild_id=eq.{guild_id}&order=awarded_at.desc&limit=200",
    ):
        wk = str(row["week_key"])
        if wk in existing:
            continue
        uid = int(row["user_id"])
        peers = database._select(
            "winners",
            f"?select=user_id&guild_id=eq.{guild_id}&week_key=eq.{database._eq(wk)}",
        )
        winner_ids = sorted({int(p["user_id"]) for p in peers})
        database.save_completed_game(
            guild_id,
            wk,
            winner_ids=winner_ids,
            closed_at=str(row.get("awarded_at") or database.utc_now_iso()),
        )
        existing.add(wk)


def _enrich_winners_from_discord(guild_id: int, winners: list[dict[str, Any]]) -> list[dict[str, Any]]:
    bot = app_state.bot
    if not bot or not app_state.bot_ready:
        return winners
    guild = bot.get_guild(guild_id)
    if not guild:
        return winners
    out: list[dict[str, Any]] = []
    for row in winners:
        uid = int(row.get("user_id", 0))
        name = str(row.get("username") or "").strip()
        placeholder = not name or name in (f"Player {uid}", f"User {uid}")
        if placeholder:
            member = guild.get_member(uid)
            if member:
                name = str(member.display_name or member.name)
                database.upsert_user(uid, name)
        out.append({"user_id": uid, "username": name or f"Player {uid}"})
    return out


def get_game_history(limit: int = 20) -> list[dict[str, Any]]:
    gid = _guild_id()
    cap = min(max(limit, 1), 50)
    rows = database.list_completed_games(gid, limit=cap)
    if not rows:
        _backfill_completed_games_from_audit(gid)
        rows = database.list_completed_games(gid, limit=cap)

    games: list[dict[str, Any]] = []
    for row in rows:
        raw_ids = row.get("winner_ids") or []
        winner_ids = sorted(int(x) for x in raw_ids) if isinstance(raw_ids, list) else []
        stocks = row.get("winning_stocks") or {}
        if not isinstance(stocks, dict):
            stocks = {}
        vote_totals = row.get("vote_totals") or {}
        if not isinstance(vote_totals, dict):
            vote_totals = {}
        winners = row.get("winners") or []
        if not isinstance(winners, list):
            winners = []
        wk = str(row["week_key"])
        if not any(vote_totals.get(cat) for cat in CATEGORIES):
            live_totals = database.vote_totals_for_week(gid, wk)
            if any(live_totals.get(cat) for cat in CATEGORIES):
                vote_totals = live_totals
        if not any(stocks.get(cat) for cat in CATEGORIES):
            live = database.winning_stocks_for_week(gid, wk)
            if any(live.get(cat) for cat in CATEGORIES):
                stocks = live
        if not winners and winner_ids:
            winners = database.winners_payload(winner_ids)
        elif winners and winner_ids:
            known = {int(w.get("user_id", 0)) for w in winners if isinstance(w, dict)}
            missing = [uid for uid in winner_ids if uid not in known]
            if missing:
                names = database.usernames_for_discord_ids(missing)
                for uid in missing:
                    winners.append({"user_id": uid, "username": names.get(uid) or f"Player {uid}"})
        winners = _enrich_winners_from_discord(gid, winners)
        games.append(
            {
                "week_key": wk,
                "closed_at": row.get("closed_at"),
                "winner_ids": winner_ids,
                "winners": winners,
                "category_titles": CATEGORY_TITLES,
                "winning_stocks": stocks,
                "vote_totals": vote_totals,
            }
        )
    return games


def get_audit_logs(limit: int = 50) -> list[dict[str, Any]]:
    gid = _guild_id()
    return database._select(
        "audit_logs",
        # Billing events are logged without a guild; show them too.
        f"?select=*&or=(guild_id.eq.{gid},guild_id.is.null)&order=created_at.desc&limit={limit}",
    )


def get_subscriptions(limit: int = 100) -> list[dict[str, Any]]:
    return database._select(
        "subscriptions",
        f"?select=*&order=updated_at.desc&limit={limit}",
    )


def get_users(limit: int = 200) -> list[dict[str, Any]]:
    return database.list_users(limit=limit)


_ENDED_SUBSCRIPTION_STATUSES = {"canceled", "incomplete_expired"}


async def delete_user(discord_id: int, reason: str) -> dict[str, Any]:
    """Delete a member everywhere so the same Discord account can register again cleanly.

    The website account goes first: if it refuses (for example a vote is mid-reservation)
    nothing on the bot side has changed yet. The Discord member stays in the server.
    """
    reason = (reason or "").strip()
    if not 5 <= len(reason) <= 500:
        raise ValueError("Add a reason between 5 and 500 characters.")
    if not site_bridge.is_configured():
        raise RuntimeError("BRIDGE_SECRET is not set on the bot, so the website account cannot be deleted.")

    try:
        site = await asyncio.to_thread(
            site_bridge.post,
            "/api/bridge/delete-customer",
            {"discord_id": str(discord_id), "reason": reason},
        )
    except site_bridge.SiteBridgeError as exc:
        raise ValueError(f"Website: {exc}") from exc

    canceled_subscription = None
    sub = database.get_subscription(discord_id)
    sub_id = (sub or {}).get("stripe_subscription_id")
    if sub and sub.get("status") not in _ENDED_SUBSCRIPTION_STATUSES:
        if sub_id:
            # Missing IDs are leftovers from an older Stripe account or sandbox.
            current = await asyncio.to_thread(stripe_client.retrieve_subscription, str(sub_id))
            if current and current.get("status") not in _ENDED_SUBSCRIPTION_STATUSES:
                await asyncio.to_thread(stripe_client.cancel_subscription, str(sub_id))
                canceled_subscription = str(sub_id)
        database.upsert_subscription(
            discord_id,
            status="canceled",
            canceled_at=database.utc_now_iso(),
            last_event_type="crm_user_deleted",
        )

    role_removed = False
    bot = app_state.bot
    billing = bot.get_cog("BillingCog") if bot else None
    if billing is not None and app_state.bot_ready:
        role_removed = await billing._set_player_role(discord_id, False, reason="crm_user_deleted")
        for guild in bot.guilds:
            member = await billing._resolve_member(guild, discord_id)
            if member:
                await billing._ensure_npc_role(member)

    profile_removed = database.delete_user(discord_id)
    result = {
        "ok": True,
        "discord_id": str(discord_id),
        "site_account_deleted": bool(site.get("deleted")),
        "site_user_id": site.get("user_id"),
        "canceled_subscription": canceled_subscription,
        "player_role_removed": role_removed,
        "profile_removed": profile_removed,
    }
    try:
        gid = _guild_id()
    except Exception:
        gid = None
    database.log_event(gid, "crm_user_deleted", {**result, "reason": reason})
    return result


def export_backup() -> dict[str, Any]:
    try:
        gid = _guild_id()
    except Exception:
        gid = None
    return database.export_game_backup(gid)
