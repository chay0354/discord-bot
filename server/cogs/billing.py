from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any
from weakref import WeakValueDictionary

from aiohttp import web
import discord
from discord.ext import commands, tasks

import database
import game_copy
from config import (
    CHANNEL_MOD,
    EXTRA_VOTE_PACK_SIZE,
    MANAGE_SUBSCRIPTION_CHANNEL_CANDIDATES,
    ROLE_NPC,
    ROLE_PLAYER,
    ROLE_WINNER,
    SUBSCRIBE_CHANNEL_CANDIDATES,
    STRIPE_WEBHOOK_HOST,
    STRIPE_WEBHOOK_PORT,
    StripeSettings,
)
from discord_names import find_game_role, find_text_channel, logical_role_key, member_role_keys
from services.email_client import send_email, subscription_email
from services.stripe_client import (
    StripeClientError,
    StripeCustomerMissing,
    create_billing_portal_session,
    retrieve_subscription,
    verify_webhook_signature,
)

# Stripe events the bot acts on.
HANDLED_STRIPE_EVENTS = {
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "invoice.payment_succeeded",
    "invoice.paid",
    "invoice.payment_failed",
}

ACTIVE_STATUSES = {"active", "trialing", "active_until_period_end", "past_due_grace"}
# Stripe can take a few hours to collect an automatic renewal. Keep PLAYER during that window.
RENEWAL_GRACE = timedelta(hours=3)
_webhook_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def _find_text_channel(guild: discord.Guild, name: str) -> discord.TextChannel | None:
    return find_text_channel(guild, name)


def find_subscribe_channel(guild: discord.Guild) -> discord.TextChannel | None:
    for name in SUBSCRIBE_CHANNEL_CANDIDATES:
        ch = _find_text_channel(guild, name)
        if ch:
            return ch
    return None


def find_manage_subscription_channel(guild: discord.Guild) -> discord.TextChannel | None:
    for name in MANAGE_SUBSCRIPTION_CHANNEL_CANDIDATES:
        ch = _find_text_channel(guild, name)
        if ch:
            return ch
    return None


def find_player_channel(guild: discord.Guild) -> discord.TextChannel | None:
    """Legacy alias — subscribe / new PLAYER channel."""
    return find_subscribe_channel(guild)


def _stripe_link_view(url: str, *, label: str) -> discord.ui.View:
    """Discord link button opens the URL in the browser (Stripe checkout / portal)."""
    view = discord.ui.View(timeout=600)
    view.add_item(discord.ui.Button(label=label, style=discord.ButtonStyle.link, url=url))
    return view


WEBSITE_REGISTER_URL = os.getenv("WEBSITE_REGISTER_URL", "https://memestock.shop/register")
RENEW_URL = os.getenv("SITE_URL", "https://memestock.shop").rstrip("/") + "/player"


def _missing_billing_message() -> str:
    return (
        "No active billing account was found for you. "
        f"Subscribe on the website to start one: {WEBSITE_REGISTER_URL}"
    )


def player_subscribe_embed() -> discord.Embed:
    return discord.Embed(
        title="Subscribe to PLAYER",
        description=(
            "Become a **PLAYER** subscriber:\n"
            "• **5 votes** per category each week (vs 1 as NPC) — you may put multiple votes on the same ticker\n"
            "• Access to **live leaderboard** channels\n"
            "• Ticker pick channels during pre-vote\n"
            "• Option to buy extra votes in the extra-votes channel\n\n"
            "Membership is **$39.99 per week**.\n"
            "Click **Register** to open the website sign-up page.\n\n"
            f"{game_copy.NOT_INVESTMENT_ADVICE}"
        ),
        color=discord.Color.green(),
    )


def player_manage_embed() -> discord.Embed:
    return discord.Embed(
        title="Manage your subscription",
        description=(
            "Already subscribed? Use **Manage subscription** to open the Stripe billing portal.\n\n"
            "There you can update your payment method, view invoices, or cancel your plan."
        ),
        color=discord.Color.blurple(),
    )


async def _ephemeral_billing_error(interaction: discord.Interaction, message: str) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except Exception:
        pass


class PlayerSubscribeOnlyView(discord.ui.View):
    """Link button. Discord opens the website; the bot does not handle the click."""

    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot
        self.add_item(
            discord.ui.Button(
                label="Register",
                style=discord.ButtonStyle.link,
                url=WEBSITE_REGISTER_URL,
            )
        )


class PlayerManageSubscriptionView(discord.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Manage subscription",
        style=discord.ButtonStyle.secondary,
        custom_id="billing:manage",
    )
    async def manage_button(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        try:
            if not interaction.guild:
                await interaction.response.send_message("Use this in the server.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            subscription = database.get_subscription(interaction.user.id)
            customer_id = subscription.get("stripe_customer_id") if subscription else None
            if not customer_id:
                sub_ch = find_subscribe_channel(interaction.guild)
                hint = sub_ch.mention if sub_ch else "the **Subscribe** channel"
                await interaction.followup.send(
                    f"No billing account found yet. Subscribe first in {hint}.",
                    ephemeral=True,
                )
                return
            url = await asyncio.to_thread(create_billing_portal_session, customer_id)
            await interaction.followup.send(
                "Tap **Manage billing** to open the Stripe customer portal.",
                view=_stripe_link_view(url, label="Manage billing"),
                ephemeral=True,
            )
        except StripeCustomerMissing:
            await _ephemeral_billing_error(interaction, _missing_billing_message())
        except StripeClientError as exc:
            await _ephemeral_billing_error(interaction, f"Billing portal unavailable: {exc}")
        except Exception as exc:
            await _ephemeral_billing_error(interaction, f"Manage failed: {exc}")


async def _refresh_channel_panel(
    guild: discord.Guild,
    bot: commands.Bot,
    channel: discord.TextChannel,
    *,
    embed: discord.Embed,
    view: discord.ui.View,
    label: str,
) -> discord.Message | None:
    me = guild.me or (guild.get_member(bot.user.id) if bot.user else None)
    if not me:
        return None
    removed = 0
    async for message in channel.history(limit=100):
        if message.author.id != me.id:
            continue
        try:
            await message.delete()
            removed += 1
        except (discord.Forbidden, discord.HTTPException):
            pass
    panel = await channel.send(embed=embed, view=view)
    print(
        f"[billing] Posted {label} panel in #{channel.name} "
        f"(deleted {removed} old bot message(s), message_id={panel.id})",
        flush=True,
    )
    return panel


async def refresh_subscribe_panel(guild: discord.Guild, bot: commands.Bot) -> discord.TextChannel | None:
    settings = StripeSettings()
    if not settings.secret_key or not settings.price_id:
        print("[billing] Skipping subscribe panel (Stripe env missing)", flush=True)
        return None
    channel = find_subscribe_channel(guild)
    if not channel:
        print(
            f"[billing] No subscribe channel in guild {guild.id} "
            f"(candidates: {', '.join(SUBSCRIBE_CHANNEL_CANDIDATES)})",
            flush=True,
        )
        return None
    await _refresh_channel_panel(
        guild, bot, channel,
        embed=player_subscribe_embed(),
        view=PlayerSubscribeOnlyView(bot),
        label="subscribe",
    )
    return channel


async def refresh_manage_subscription_panel(
    guild: discord.Guild, bot: commands.Bot
) -> discord.TextChannel | None:
    settings = StripeSettings()
    if not settings.secret_key:
        print("[billing] Skipping manage panel (STRIPE_SECRET_KEY missing)", flush=True)
        return None
    channel = find_manage_subscription_channel(guild)
    if not channel:
        print(
            f"[billing] No manage-subscription channel in guild {guild.id} "
            f"(candidates: {', '.join(MANAGE_SUBSCRIPTION_CHANNEL_CANDIDATES)})",
            flush=True,
        )
        return None
    await _refresh_channel_panel(
        guild, bot, channel,
        embed=player_manage_embed(),
        view=PlayerManageSubscriptionView(bot),
        label="manage-subscription",
    )
    return channel


async def refresh_billing_panels(guild: discord.Guild, bot: commands.Bot) -> tuple[
    discord.TextChannel | None, discord.TextChannel | None
]:
    sub = await refresh_subscribe_panel(guild, bot)
    manage = await refresh_manage_subscription_panel(guild, bot)
    return sub, manage


async def refresh_player_subscribe_panel(guild: discord.Guild, bot: commands.Bot) -> discord.TextChannel | None:
    """Legacy entry — refreshes both billing panels; returns subscribe channel."""
    sub, _ = await refresh_billing_panels(guild, bot)
    return sub


def _grace_deadline(value: str | None) -> datetime | None:
    """The grace deadline is stored in payment_status while status is past_due_grace."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _first_charge_after_trial(obj: dict[str, Any], subscription: dict[str, Any] | None) -> bool:
    """The invoice that ends a WINNER-hold trial covers the trial period; it is a start, not a renewal."""
    trial_end = (subscription or {}).get("trial_end")
    if not trial_end or obj.get("object") != "invoice":
        return False
    try:
        return int(obj.get("period_end") or 0) <= int(trial_end)
    except (TypeError, ValueError):
        return False


def _membership_status(
    *,
    status: str,
    event_type: str,
    prior: dict[str, Any] | None,
    payment_status: str | None,
    cancel_at_period_end: bool,
    now: datetime | None = None,
) -> tuple[str, str | None]:
    """Keep a paying member's PLAYER role while an automatic renewal charge is still open.

    A first payment that never succeeded does not get this window. Turning renewal
    off still ends at the paid period. A canceled subscription ends immediately.
    """
    now = now or datetime.now(timezone.utc)
    if event_type == "customer.subscription.deleted" or status == "canceled":
        return "canceled", payment_status
    if status == "incomplete_expired":
        return status, payment_status
    if cancel_at_period_end and status == "active" and event_type != "invoice.payment_failed":
        return "active_until_period_end", payment_status
    failing = event_type == "invoice.payment_failed" or status in {"past_due", "unpaid"}
    if not failing:
        return status, payment_status
    if cancel_at_period_end and status == "active":
        return "active_until_period_end", payment_status
    prior_status = (prior or {}).get("status")
    if prior_status not in {"active", "active_until_period_end", "past_due_grace"}:
        return "payment_failed", "failed"
    deadline = _grace_deadline((prior or {}).get("payment_status")) if prior_status == "past_due_grace" else None
    if deadline is None:
        deadline = now + RENEWAL_GRACE
    if deadline <= now:
        return "payment_failed", "failed"
    return "past_due_grace", deadline.isoformat()


def _period_end_from_subscription(subscription: dict[str, Any]) -> str | None:
    raw = subscription.get("current_period_end")
    if not raw:
        # Newer Stripe API nests the period end on each subscription item.
        items = ((subscription.get("items") or {}).get("data") or [])
        for item in items:
            raw = item.get("current_period_end")
            if raw:
                break
    if not raw:
        return None
    try:
        return datetime.fromtimestamp(int(raw), tz=timezone.utc).isoformat()
    except (ValueError, TypeError, OSError):
        return None


def _subscription_id_from_payload(obj: dict[str, Any]) -> str | None:
    kind = obj.get("object")
    if kind == "subscription":
        return obj.get("id")
    raw = obj.get("subscription")
    if not raw and kind == "invoice":
        # Stripe API 2025-03+ moved invoice.subscription under parent.
        raw = ((obj.get("parent") or {}).get("subscription_details") or {}).get("subscription")
    if isinstance(raw, dict):
        raw = raw.get("id")
    return str(raw) if raw else None


def _discord_id_from_payload(obj: dict[str, Any]) -> int | None:
    for source in (obj.get("metadata") or {}, obj):
        raw = source.get("discord_id") or source.get("client_reference_id")
        if raw:
            try:
                return int(raw)
            except ValueError:
                return None
    return None


def _marketing_consent_from_session(obj: dict[str, Any]) -> bool:
    consent = obj.get("consent") or {}
    promotions = consent.get("promotions")
    return promotions == "opt_in"


class BillingCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._runner: web.AppRunner | None = None
        self._panels_posted = False

    async def cog_load(self) -> None:
        self.bot.add_view(PlayerSubscribeOnlyView(self.bot))
        self.bot.add_view(PlayerManageSubscriptionView(self.bot))
        if not self._npc_reconcile_loop.is_running():
            self._npc_reconcile_loop.start()
        settings = StripeSettings()
        api_port = int(os.getenv("PORT", os.getenv("CRM_API_PORT", "8000")))
        webhook_port = int(os.getenv("STRIPE_WEBHOOK_PORT", str(STRIPE_WEBHOOK_PORT)))
        use_api_webhook = bool(os.getenv("PORT")) or webhook_port == api_port
        if use_api_webhook:
            print(
                f"[billing] Stripe webhook on CRM API at POST /stripe/webhook (port {api_port})",
                flush=True,
            )
            return
        if not settings.webhook_secret:
            print("[billing] Stripe webhook server disabled (no STRIPE_WEBHOOK_SECRET)", flush=True)
            return
        self._runner = web.AppRunner(self._app())
        await self._runner.setup()
        site = web.TCPSite(self._runner, STRIPE_WEBHOOK_HOST, STRIPE_WEBHOOK_PORT)
        await site.start()
        print(f"[billing] Stripe webhook listening on {STRIPE_WEBHOOK_HOST}:{STRIPE_WEBHOOK_PORT}", flush=True)

    async def cog_unload(self) -> None:
        self._npc_reconcile_loop.cancel()
        if self._runner:
            await self._runner.cleanup()

    def _app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/stripe/webhook", self._handle_webhook)
        return app

    async def _refresh_subscribe_panels(self) -> None:
        await self.bot.wait_until_ready()
        await asyncio.sleep(2)
        for guild in self.bot.guilds:
            try:
                await refresh_billing_panels(guild, self.bot)
            except Exception as exc:
                print(f"[billing] Billing panel refresh failed for {guild.id}: {exc!r}", flush=True)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self._panels_posted:
            return
        self._panels_posted = True
        self.bot.loop.create_task(self._refresh_subscribe_panels())

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Default every new member to NPC, or PLAYER if they already paid.

        Covers the case where someone pays before joining the server, or where
        the member cache missed during the original webhook. Bots are skipped.
        """
        if member.bot:
            return
        try:
            if database.is_paid_member(member.id):
                await self._set_player_role(member.id, True, reason="paid_member_join")
            # New unpaid members stay roleless so only #RULES is visible
            # until they react on the rules gate (NPC).
        except Exception as exc:  # noqa: BLE001
            print(f"[billing] on_member_join reconcile failed for {member.id}: {exc!r}", flush=True)

    async def _ensure_npc_role(self, member: discord.Member) -> bool:
        """Give a member the NPC role unless they already hold PLAYER/WINNER/NPC."""
        existing = member_role_keys(member)
        if {"PLAYER", "WINNER", "NPC"} & existing:
            return False
        role = find_game_role(member.guild, "NPC")
        if not role:
            await self._mod_log(
                member.guild, "NPC role missing",
                f"Role `{ROLE_NPC}` not found — cannot auto-assign it to <@{member.id}>.",
                discord.Color.orange(),
            )
            return False
        me = member.guild.me
        if me and role >= me.top_role:
            await self._mod_log(
                member.guild, "NPC role hierarchy error",
                f"`{ROLE_NPC}` is above my highest role, so I cannot assign it to "
                f"<@{member.id}>. Move my bot role above `{ROLE_NPC}` in Server Settings → Roles.",
                discord.Color.orange(),
            )
            return False
        try:
            await member.add_roles(role, reason="New member default role")
            database.log_event(
                member.guild.id,
                "npc_role_granted",
                {"discord_id": member.id, "reason": "member_join_auto"},
            )
            return True
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"[billing] could not add NPC role to {member.id}: {exc!r}", flush=True)
            return False

    async def _retire_missing_subscriptions(self) -> int:
        """A subscription id from an old Stripe account no longer exists. End it locally
        so it cannot keep PLAYER or block a later delete."""
        retired = 0
        for row in database.open_subscriptions():
            sub_id = str(row.get("stripe_subscription_id") or "")
            discord_id = row.get("discord_id")
            if not sub_id or not discord_id:
                continue
            try:
                current = await asyncio.to_thread(retrieve_subscription, sub_id)
            except Exception as exc:  # noqa: BLE001
                print(f"[billing] could not check subscription {sub_id}: {exc!r}", flush=True)
                continue
            if current is not None:
                continue
            discord_id = int(discord_id)
            database.upsert_subscription(
                discord_id,
                status="canceled",
                canceled_at=database.utc_now_iso(),
                last_event_type="stripe_subscription_missing",
            )
            database.log_event(
                None,
                "stripe_subscription_missing",
                {"discord_id": discord_id, "stripe_subscription_id": sub_id},
            )
            await self._set_player_role(discord_id, False, reason="stripe_subscription_missing")
            if str(row.get("status") or "") in ACTIVE_STATUSES:
                await self._notify_membership_ended(discord_id, sub_id)
            retired += 1
        return retired

    async def _expire_complimentary_access(self) -> int:
        """End CRM-granted access once its end date passes."""
        import crm_admin

        expired = 0
        for discord_id in await asyncio.to_thread(crm_admin.expired_complimentary_ids):
            database.upsert_subscription(
                discord_id,
                status="canceled",
                canceled_at=database.utc_now_iso(),
                last_event_type="crm_grant_expired",
            )
            await self._set_player_role(discord_id, False, reason="crm_grant_expired")
            database.log_event(None, "crm_grant_expired", {"discord_id": discord_id})
            expired += 1
        return expired

    async def _expire_renewal_grace(self) -> int:
        """Remove PLAYER once the renewal charge has had its three hours."""
        expired = 0
        now = datetime.now(timezone.utc)
        for row in database.grace_subscriptions():
            discord_id = row.get("discord_id")
            if not discord_id:
                continue
            deadline = _grace_deadline(str(row.get("payment_status") or ""))
            if deadline and deadline > now:
                continue
            discord_id = int(discord_id)
            database.upsert_subscription(
                discord_id,
                status="payment_failed",
                payment_status="failed",
                last_event_type="renewal_grace_ended",
            )
            await self._set_player_role(discord_id, False, reason="renewal_grace_ended")
            database.log_event(
                None,
                "renewal_grace_ended",
                {"discord_id": discord_id},
            )
            await self._notify_membership_ended(discord_id, str(row.get("stripe_subscription_id") or ""))
            expired += 1
        return expired

    @tasks.loop(minutes=5)
    async def _npc_reconcile_loop(self) -> None:
        """Safety net: ensure every member has a role even if the join event was
        missed (e.g. members intent off, downtime, cache miss). Runs on startup
        and every 5 minutes."""
        try:
            await self._expire_renewal_grace()
        except Exception as exc:  # noqa: BLE001
            print(f"[billing] renewal grace check failed: {exc!r}", flush=True)
        try:
            await self._retire_missing_subscriptions()
        except Exception as exc:  # noqa: BLE001
            print(f"[billing] stale subscription check failed: {exc!r}", flush=True)
        try:
            await self._expire_complimentary_access()
        except Exception as exc:  # noqa: BLE001
            print(f"[billing] complimentary expiry check failed: {exc!r}", flush=True)
        for guild in list(self.bot.guilds):
            try:
                await self._reconcile_all_npc(guild)
            except Exception as exc:  # noqa: BLE001
                print(f"[billing] NPC reconcile failed for guild {guild.id}: {exc!r}", flush=True)

    @_npc_reconcile_loop.before_loop
    async def _before_npc_reconcile(self) -> None:
        await self.bot.wait_until_ready()

    async def _reconcile_all_npc(self, guild: discord.Guild) -> int:
        """Give NPC to every non-bot member that has no PLAYER/WINNER/NPC role.
        Returns the number of members updated."""
        try:
            # chunk() can hang on some gateways; don't let it stall the loop.
            await asyncio.wait_for(guild.chunk(), timeout=30)
        except Exception:
            pass  # fall back to whatever members are already cached
        assigned = 0
        try:
            paid_ids = await asyncio.to_thread(database.paid_member_ids)
        except Exception:
            paid_ids = set()
        for member in guild.members:
            if member.bot:
                continue
            existing = member_role_keys(member)
            if member.id in paid_ids and not ({"PLAYER", "WINNER"} & existing):
                if await self._set_player_role(member.id, True, reason="npc_reconcile_paid"):
                    assigned += 1
                continue
            # Heal legacy conflicts: a PLAYER/WINNER must not also carry NPC,
            # otherwise channel overwrites collide (NPC 'view' allow leaks the
            # subscribe funnel past the PLAYER deny).
            if "NPC" in existing and ({"PLAYER", "WINNER"} & existing):
                keep = ROLE_PLAYER if "PLAYER" in existing else ROLE_WINNER
                await self._strip_conflicting_roles(member, keep=keep, reason="npc_reconcile")
            if {"PLAYER", "WINNER", "NPC"} & existing:
                continue
            # Paid members without PLAYER still get promoted. Roleless unpaid
            # members stay hidden (only RULES) until they pass the rules gate.
            try:
                if database.is_paid_member(member.id):
                    if await self._set_player_role(member.id, True, reason="npc_reconcile_paid"):
                        assigned += 1
            except Exception:
                pass
        if assigned:
            print(f"[billing] NPC reconcile assigned {assigned} role(s) in guild {guild.id}", flush=True)
        return assigned

    async def _mod_log(self, guild: discord.Guild | None, title: str, body: str, color: discord.Color) -> None:
        if not guild:
            return
        ch = _find_text_channel(guild, CHANNEL_MOD)
        if not ch:
            return
        try:
            await ch.send(embed=discord.Embed(title=title, description=body, color=color))
        except Exception:
            pass

    async def _resolve_member(self, guild: discord.Guild, discord_id: int) -> discord.Member | None:
        member = guild.get_member(discord_id)
        if member:
            return member
        # Cache miss (common right after payment): fetch from the API.
        try:
            return await guild.fetch_member(discord_id)
        except (discord.NotFound, discord.HTTPException, discord.Forbidden):
            return None

    async def _dm_user(self, discord_id: int, content: str) -> bool:
        """Best-effort DM. Returns True if delivered."""
        for guild in self.bot.guilds:
            member = await self._resolve_member(guild, discord_id)
            if not member:
                continue
            try:
                await member.send(content)
                return True
            except (discord.Forbidden, discord.HTTPException):
                return False
        return False

    async def _strip_conflicting_roles(
        self,
        member: discord.Member,
        *,
        keep: str,
        reason: str,
    ) -> None:
        """Enforce single-tier membership: a member may hold exactly one of
        {NPC, PLAYER, WINNER} at a time (ADMIN is orthogonal staff). Removes
        every tier role except ``keep``.

        Holding two tier roles at once produces ambiguous channel access — e.g.
        a member with NPC+PLAYER still sees the subscribe/upsell channel because
        the NPC ``view`` allow overrides the PLAYER ``view`` deny — and would
        otherwise rely on snapshot precedence to stay eligibility-correct. We
        keep the role state itself clean so permissions are never contradictory.
        """
        keep_key = logical_role_key(keep) or keep.upper()
        for role_name in (ROLE_NPC, ROLE_PLAYER, ROLE_WINNER):
            if logical_role_key(role_name) == keep_key:
                continue
            role = find_game_role(member.guild, role_name)
            if role and role not in member.roles:
                role = None
            if not role:
                continue
            try:
                await member.remove_roles(role, reason=f"{reason} — single-tier cleanup")
                database.log_event(
                    member.guild.id,
                    "tier_role_cleanup",
                    {"discord_id": member.id, "removed": role_name, "kept": keep, "reason": reason},
                )
            except (discord.Forbidden, discord.HTTPException) as exc:
                print(
                    f"[billing] could not strip {role_name} from {member.id}: {exc!r}",
                    flush=True,
                )

    async def _set_player_role(
        self,
        discord_id: int,
        active: bool,
        *,
        reason: str = "stripe_subscription",
    ) -> bool:
        """Add/remove PLAYER role across guilds. Returns True if a change applied.

        Role assignment is independent from DMs/emails so a blocked DM can never
        prevent the PLAYER role from being granted (root cause of the demo bug).
        """
        if active and self._defer_player_for_active_winner(discord_id, reason):
            return False
        changed = False
        found_member = False
        for guild in self.bot.guilds:
            member = await self._resolve_member(guild, discord_id)
            if not member:
                continue
            found_member = True
            role = find_game_role(guild, "PLAYER")
            if not role:
                await self._mod_log(
                    guild, "PLAYER role missing",
                    f"Role `{ROLE_PLAYER}` not found — cannot update <@{discord_id}>.",
                    discord.Color.red(),
                )
                continue
            me = guild.me
            if me and role >= me.top_role:
                await self._mod_log(
                    guild, "PLAYER role hierarchy error",
                    f"`{ROLE_PLAYER}` is above my highest role, so I cannot assign it to "
                    f"<@{discord_id}>. Move my bot role above `{ROLE_PLAYER}` in Server Settings → Roles.",
                    discord.Color.red(),
                )
                continue
            try:
                if active and role not in member.roles:
                    await member.add_roles(role, reason=reason)
                    changed = True
                    database.log_event(
                        guild.id,
                        "player_role_granted",
                        {"discord_id": discord_id, "reason": reason},
                    )
                    # PLAYER supersedes NPC/WINNER — drop them so the member
                    # holds a single, unambiguous tier role.
                    await self._strip_conflicting_roles(member, keep=ROLE_PLAYER, reason=reason)
                elif not active and role in member.roles:
                    await member.remove_roles(role, reason=reason)
                    changed = True
                    # member.roles is not refreshed until the gateway event, so decide from the old set.
                    if not {"WINNER", "NPC"} & (member_role_keys(member) - {"PLAYER"}):
                        npc = find_game_role(guild, "NPC")
                        if npc and not (me and npc >= me.top_role):
                            await member.add_roles(npc, reason=f"{reason} — back to NPC")
                    database.log_event(
                        guild.id,
                        "player_role_removed",
                        {
                            "discord_id": discord_id,
                            "reason": reason,
                            "subscription_status": (database.get_subscription(discord_id) or {}).get("status"),
                        },
                    )
            except discord.Forbidden:
                await self._mod_log(
                    guild, "PLAYER role permission error",
                    f"Missing Manage Roles permission to update <@{discord_id}>.",
                    discord.Color.red(),
                )
            except discord.HTTPException as exc:
                await self._mod_log(
                    guild, "PLAYER role update failed",
                    f"Could not update <@{discord_id}>: {exc}.",
                    discord.Color.orange(),
                )
        if active and not found_member and self.bot.guilds:
            await self._mod_log(
                self.bot.guilds[0],
                "PLAYER role pending",
                f"<@{discord_id}> has an active subscription but is not in the server yet "
                "(or the member cache missed). Role will be granted on join or the next "
                "5-minute reconcile.",
                discord.Color.orange(),
            )
        return changed

    def _defer_player_for_active_winner(self, discord_id: int, reason: str) -> bool:
        """A WINNER who starts a subscription keeps that role until the grant ends.

        The website creates that subscription as ``trialing`` until the grant
        expiry, so the paid week has not started. PLAYER waits for the first
        paid invoice, even when WINNER ended early (manual close or admin test):
        the scheduler then ends the Stripe trial so the charge happens at once.
        """
        try:
            status = (database.get_subscription(discord_id) or {}).get("status")
            if status != "trialing":
                return False
            hold = database.active_winner_until(discord_id)
        except Exception:
            return False
        if hold:
            database.log_event(
                None,
                "player_role_deferred",
                {"discord_id": discord_id, "until": hold, "reason": reason},
            )
        return True

    async def _notify_membership_ended(self, discord_id: int, subscription_id: str | None) -> None:
        """One email and one Discord DM when a membership actually ends."""
        if not database.claim_stripe_event(
            f"notify_ended_{subscription_id or discord_id}", "notify.canceled"
        ):
            return
        contact = database.get_user(discord_id) or {}
        await self._notify(
            discord_id,
            "canceled",
            username=contact.get("username"),
            email=contact.get("email"),
            period_end=None,
        )

    async def _notify(
        self,
        discord_id: int,
        kind: str,
        *,
        username: str | None,
        email: str | None,
        period_end: str | None,
    ) -> None:
        """Send the lifecycle DM + email for a state transition (best-effort)."""
        dm_messages = {
            "welcome": "🎉 Your subscription is active — **PLAYER** role added. You now get 5 votes per category and access to live leaderboards.",
            "winner_hold": (
                "Your payment details have been saved, and your card will be charged once your WINNER role expires. "
                "If the payment is successful, you'll automatically receive the PLAYER role.\n"
                "In the meantime, keep enjoying your WINNER perks!"
            ),
            "renewal": f"✅ Your PLAYER subscription renewed. Access continues until `{period_end or 'next period'}`.",
            "cancel_scheduled": f"Your subscription will not renew. You keep PLAYER access until `{period_end or 'period end'}`.",
            "canceled": (
                "Your PLAYER membership has ended and is not continuing. "
                f"If you want to renew it, open {RENEW_URL}"
            ),
            "payment_failed": "⚠️ Your latest payment failed. PLAYER stays for about 3 hours while the renewal charge completes. If it still has not gone through, PLAYER is removed.",
            "payment_declined": (
                "⚠️ Your payment did not go through, so the **PLAYER** role was not added. "
                f"You can try again with another card here: {RENEW_URL}"
            ),
        }
        dm = dm_messages.get(kind)
        if dm:
            await self._dm_user(discord_id, dm)
        tpl = subscription_email(kind, username=username, period_end=period_end)
        if tpl and email:
            await asyncio.to_thread(send_email, email, tpl["subject"], tpl["html"], tpl["text"])

    def _resolve_discord_id(self, obj: dict[str, Any], subscription: dict[str, Any] | None) -> tuple[int | None, str]:
        """Resolve the owning Discord user, never guessing by email.

        Priority: explicit metadata/client_reference_id on the event/subscription,
        then a stored mapping from stripe_customer_id. Returns (id, source).
        """
        discord_id = _discord_id_from_payload(obj)
        if discord_id:
            return discord_id, "event_metadata"
        if subscription:
            discord_id = _discord_id_from_payload(subscription)
            if discord_id:
                return discord_id, "subscription_metadata"
        customer_id = (subscription or obj).get("customer")
        if customer_id:
            existing = database.get_subscription_by_customer(str(customer_id))
            if existing and existing.get("discord_id"):
                return int(existing["discord_id"]), "customer_mapping"
        return None, "unresolved"

    async def _sync_subscription(
        self, obj: dict[str, Any], event_type: str, event_id: str | None = None
    ) -> tuple[int | None, str | None]:
        subscription = obj if obj.get("object") == "subscription" else None
        subscription_id = _subscription_id_from_payload(obj)
        if subscription_id and not subscription:
            try:
                subscription = await asyncio.to_thread(retrieve_subscription, str(subscription_id))
            except Exception:
                subscription = None

        discord_id, source = self._resolve_discord_id(obj, subscription)
        if not discord_id:
            database.log_event(None, "stripe_webhook_unresolved", {"type": event_type, "event_id": event_id})
            print(f"[billing] Could not map {event_type} ({event_id}) to a Discord user", flush=True)
            return None, None

        customer_id = str((subscription or obj).get("customer") or "")

        # Mapping-safety guard: a Stripe customer must never flip to a different
        # Discord account. If the event metadata disagrees with the stored owner,
        # trust the stored owner and alert mods instead of silently reassigning.
        if customer_id and source == "event_metadata":
            existing = database.get_subscription_by_customer(customer_id)
            if existing and existing.get("discord_id") and int(existing["discord_id"]) != discord_id:
                owner = int(existing["discord_id"])
                await self._mod_log(
                    self.bot.guilds[0] if self.bot.guilds else None,
                    "Stripe mapping conflict",
                    f"Customer `{customer_id}` is already linked to <@{owner}> but event "
                    f"`{event_type}` carried <@{discord_id}>. Keeping <@{owner}>.",
                    discord.Color.red(),
                )
                discord_id = owner

        prior = database.get_subscription(discord_id)
        prior_status = (prior or {}).get("status")
        was_active = prior_status in ACTIVE_STATUSES

        customer_details = obj.get("customer_details") or {}
        email = customer_details.get("email") or obj.get("customer_email")
        username = (obj.get("metadata") or {}).get("discord_username")
        profile = {
            "full_name": customer_details.get("name"),
            "email": email,
            "phone": (customer_details.get("phone") if isinstance(customer_details, dict) else None),
            "marketing_consent": (
                _marketing_consent_from_session(obj) if obj.get("object") == "checkout.session" else None
            ),
        }
        # Subscription/invoice events carry no profile; writing them would recreate a
        # deleted CRM user and blank the stored username.
        if username or any(v is not None for v in profile.values()):
            database.upsert_user(discord_id, username=username, **profile)

        status = (subscription or obj).get("status") or "unknown"
        if subscription is None and obj.get("object") == "invoice":
            # Invoice statuses (paid/open/void) are not membership statuses.
            status = "active" if obj.get("status") == "paid" else (prior or {}).get("status") or "unknown"
        payment_status = obj.get("payment_status") or (subscription or {}).get("collection_method")
        cancel_at_period_end = bool((subscription or {}).get("cancel_at_period_end"))
        current_period_end = _period_end_from_subscription(subscription or {})
        canceled_at_raw = (subscription or {}).get("canceled_at")
        canceled_at = (
            datetime.fromtimestamp(int(canceled_at_raw), tz=timezone.utc).isoformat()
            if canceled_at_raw else None
        )

        # A completed checkout session is a paid subscription even if the
        # subscription object could not be retrieved (root cause of demo bug:
        # session.status == "complete" was treated as inactive).
        if event_type.startswith("checkout.session."):
            if obj.get("payment_status") in {"paid", "no_payment_required"}:
                # A delayed checkout must not reactivate a subscription that
                # Stripe now reports as canceled or otherwise inactive.
                if subscription is None:
                    status = "active"
            else:
                # Checkout completion alone is not settlement (delayed methods).
                # Preserve a prior subscription until a payment event settles.
                return discord_id, "unpaid"
        status, payment_status = _membership_status(
            status=str(status or "unknown"),
            event_type=event_type,
            prior=prior,
            payment_status=str(payment_status) if payment_status else None,
            cancel_at_period_end=cancel_at_period_end,
        )

        incoming_sub_id = (subscription or {}).get("id") or _subscription_id_from_payload(obj)
        prior_sub_id = (prior or {}).get("stripe_subscription_id")
        if (
            was_active
            and status not in ACTIVE_STATUSES
            and incoming_sub_id
            and prior_sub_id
            and str(prior_sub_id) != str(incoming_sub_id)
        ):
            # A late event for an older subscription (for example one cancelled when the
            # website account was deleted) must not end the member's current subscription.
            database.log_event(
                None,
                "stripe_webhook_stale_subscription",
                {"type": event_type, "event_id": event_id, "discord_id": discord_id,
                 "incoming": str(incoming_sub_id), "current": str(prior_sub_id)},
            )
            return discord_id, (prior or {}).get("status")

        database.upsert_subscription(
            discord_id,
            status=status,
            payment_status=payment_status,
            stripe_customer_id=(subscription or obj).get("customer"),
            stripe_subscription_id=(subscription or {}).get("id") or _subscription_id_from_payload(obj),
            current_period_end=current_period_end,
            canceled_at=canceled_at,
            last_event_type=event_type,
            last_event_id=event_id,
        )
        database.log_event(
            None,
            "stripe_webhook",
            {
                "type": event_type,
                "event_id": event_id,
                "discord_id": discord_id,
                "status": status,
                "mapping_source": source,
            },
        )

        active = status in ACTIVE_STATUSES
        changed = await self._set_player_role(discord_id, active)
        hold_until = None
        if status == "trialing":
            try:
                hold_until = database.active_winner_until(discord_id)
            except Exception:
                hold_until = None

        # Notifications are driven by the state transition + event type so that
        # distinct Stripe events each map to at most one DM/email, and a duplicate
        # delivery of the same event is skipped earlier by idempotency.
        kind: str | None = None
        failing_already = prior_status in {"payment_failed", "past_due", "past_due_grace", "unpaid", "canceled"}
        if status == "past_due_grace" and not failing_already and database.claim_stripe_event(
            f"notify_failed_grace_{incoming_sub_id or discord_id}_{payment_status}", "notify.payment_failed"
        ):
            kind = "payment_failed"
        elif event_type == "invoice.payment_failed":
            # Stripe retries a failed invoice and keeps issuing weekly invoices while past due;
            # warn once when the problem starts, never after the subscription has ended.
            if not failing_already and database.claim_stripe_event(
                f"notify_failed_{obj.get('id') or event_id}", "notify.payment_failed"
            ):
                kind = "payment_failed" if status == "past_due_grace" else "payment_declined"
        elif (
            status == "canceled"
            and prior_status in ACTIVE_STATUSES
            and database.claim_stripe_event(
                f"notify_ended_{incoming_sub_id or discord_id}", "notify.canceled"
            )
        ):
            kind = "canceled"
        elif status == "active_until_period_end":
            kind = "cancel_scheduled"
        elif hold_until and (subscription or {}).get("default_payment_method") and database.claim_stripe_event(
            f"notify_winner_hold_{incoming_sub_id or discord_id}", "notify.winner_hold"
        ):
            kind = "winner_hold"
            current_period_end = hold_until
        elif (
            changed
            and active
            and (not was_active or prior_status == "trialing")
            and database.claim_stripe_event(
                f"notify_welcome_{incoming_sub_id or discord_id}", "notify.welcome"
            )
        ):
            # The first real PLAYER grant after a winner hold is the welcome,
            # not a renewal, even though Stripe's first charge uses subscription_cycle.
            kind = "welcome"
        elif (
            active
            and was_active
            and prior_status != "trialing"
            and not _first_charge_after_trial(obj, subscription)
            and event_type == "invoice.payment_succeeded"
            and obj.get("billing_reason") == "subscription_cycle"
            # invoice.paid and invoice.payment_succeeded both arrive for one renewal.
            and database.claim_stripe_event(f"notify_renewal_{obj.get('id') or event_id}", "notify.renewal")
        ):
            kind = "renewal"
        if status in {"active", "trialing"} and prior_status not in ACTIVE_STATUSES:
            database.release_stripe_event(f"notify_ended_{incoming_sub_id or discord_id}")
        if kind and not email:
            # Subscription updates often arrive without the customer email.
            # The address saved at checkout is enough for the notice.
            contact = database.get_user(discord_id) or {}
            email = contact.get("email")
            username = username or contact.get("username")
        if kind:
            await self._notify(
                discord_id, kind,
                username=username or (prior or {}).get("username"),
                email=email,
                period_end=current_period_end,
            )

        color = discord.Color.green() if active else discord.Color.orange()
        await self._mod_log(
            self.bot.guilds[0] if self.bot.guilds else None,
            "Stripe Subscription Updated",
            f"User: <@{discord_id}>\nEvent: `{event_type}`\nStatus: `{status}`\n"
            f"PLAYER active: `{active}`\nNotified: `{kind or 'none'}`\nMapping: `{source}`",
            color,
        )
        return discord_id, status

    async def _grant_purchased_votes(
        self, obj: dict[str, Any], event_id: str | None = None
    ) -> tuple[int | None, str | None]:
        """Apply a one-time extra-votes purchase. Never touches PLAYER / subscription."""
        meta = obj.get("metadata") or {}
        try:
            discord_id = int(meta.get("discord_id") or obj.get("client_reference_id") or 0)
        except (TypeError, ValueError):
            discord_id = 0
        if not discord_id:
            database.log_event(None, "extra_votes_unresolved", {"event_id": event_id})
            return None, None
        if obj.get("payment_status") not in {"paid", "no_payment_required"}:
            return discord_id, "unpaid"
        session_id = str(obj.get("id") or "")
        if not session_id:
            raise ValueError("Extra-votes checkout is missing its session id")
        try:
            guild_id = int(meta.get("guild_id") or 0)
        except (TypeError, ValueError):
            guild_id = 0
        if not guild_id and self.bot.guilds:
            guild_id = self.bot.guilds[0].id
        week_key = str(meta.get("week_key") or database.voting_week_key_for_guild(guild_id))
        try:
            pack = int(meta.get("pack_size") or EXTRA_VOTE_PACK_SIZE)
        except (TypeError, ValueError):
            pack = EXTRA_VOTE_PACK_SIZE
        if pack <= 0:
            raise ValueError("Extra-votes pack size must be positive")
        new_total = database.add_extra_vote_credits(
            guild_id, discord_id, week_key, pack, source="stripe_purchase",
            grant_id=f"stripe:{session_id}",
        )
        database.log_event(
            guild_id,
            "extra_votes_purchased",
            {
                "discord_id": discord_id,
                "week_key": week_key,
                "pack_size": pack,
                "new_total": new_total,
                "event_id": event_id,
            },
        )
        await self._mod_log(
            self.bot.guilds[0] if self.bot.guilds else None,
            "Extra votes purchased",
            f"User: <@{discord_id}>\nWeek: `{week_key}`\nAdded: **+{pack}** / category\n"
            f"Now: **{new_total}** extra votes this week.",
            discord.Color.green(),
        )
        return discord_id, "extra_votes"

    async def process_stripe_webhook_payload(
        self, payload: bytes, stripe_signature: str | None = None,
    ) -> dict[str, Any]:
        # Serialize delivery through both API listeners. A retry arriving while
        # the first delivery awaits Discord must observe its final event state.
        lock = _webhook_locks.setdefault("billing", asyncio.Lock())
        async with lock:
            return await self._process_stripe_event(payload, stripe_signature)

    async def _process_stripe_event(
        self,
        payload: bytes,
        stripe_signature: str | None = None,
    ) -> dict[str, Any]:
        settings = StripeSettings()
        if not settings.webhook_secret:
            raise ValueError("Stripe webhook signing secret is not configured")
        signature = stripe_signature or ""
        if not verify_webhook_signature(payload, signature, settings.webhook_secret):
            raise ValueError("invalid signature")
        event = json.loads(payload.decode("utf-8"))
        event_id = str(event.get("id") or "")
        event_type = event.get("type", "")
        obj = (event.get("data") or {}).get("object") or {}

        # Stripe CLI / Dashboard sometimes emit invoice.paid instead of
        # invoice.payment_succeeded — treat them as the same settlement event.
        if event_type == "invoice.paid":
            event_type = "invoice.payment_succeeded"

        if event_type not in HANDLED_STRIPE_EVENTS:
            return {"received": True, "ignored": True, "type": event_type}
        if not event_id:
            raise ValueError("Stripe event id is required")

        # Idempotency: a duplicate delivery of an already-processed event is a
        # no-op (no double role, record, email, or status change).
        if event_id:
            existing = database.get_stripe_event(event_id)
            if existing and existing.get("processed"):
                print(f"[billing] Duplicate Stripe event {event_id} ({event_type}) — skipped", flush=True)
                return {"received": True, "duplicate": True, "type": event_type}
            claimed = database.claim_stripe_event(event_id, event_type, event)
            if not claimed:
                existing = database.get_stripe_event(event_id)
                if existing and existing.get("processed"):
                    return {"received": True, "duplicate": True, "type": event_type}
                # Unprocessed existing row = Stripe retry after a failed attempt.

        try:
            meta = obj.get("metadata") or {}
            if event_type.startswith("checkout.session.") and str(meta.get("kind") or "") == "extra_votes":
                discord_id, status = await self._grant_purchased_votes(obj, event_id)
            elif event_type.startswith("checkout.session.") and obj.get("mode") not in {None, "subscription"}:
                discord_id, status = None, "ignored_checkout"
            else:
                discord_id, status = await self._sync_subscription(obj, event_type, event_id)
        except Exception as exc:  # noqa: BLE001
            database.mark_stripe_event_processed(event_id, error=repr(exc))
            database.log_event(None, "stripe_webhook_error", {"type": event_type, "event_id": event_id, "error": repr(exc)})
            print(f"[billing] Error processing {event_type} ({event_id}): {exc!r}", flush=True)
            try:
                await self._mod_log(
                    self.bot.guilds[0] if self.bot.guilds else None,
                    "Stripe Webhook Error",
                    f"Event `{event_type}` (`{event_id}`) failed and will be retried by Stripe.\n"
                    f"Error: `{exc!r}`\nSubscription status was **not** lost.",
                    discord.Color.red(),
                )
            except Exception:
                pass
            # Re-raise so Stripe retries; idempotency makes the retry safe.
            raise

        if discord_id is None and status is None:
            # Do NOT mark processed=true — Stripe (or an admin resync) can retry.
            database.mark_stripe_event_processed(event_id, error="unresolved_discord_id")
            if event_type.startswith("checkout.session."):
                raise ValueError(f"Could not resolve Discord user for {event_type}")
            return {
                "received": True,
                "unresolved": True,
                "type": event_type,
                "discord_id": None,
                "status": None,
            }

        database.mark_stripe_event_processed(event_id, discord_id=discord_id, status=status)
        return {"received": True, "type": event_type, "discord_id": discord_id, "status": status}

    async def _handle_webhook(self, request: web.Request) -> web.Response:
        try:
            result = await self.process_stripe_webhook_payload(
                await request.read(),
                request.headers.get("Stripe-Signature"),
            )
        except ValueError as exc:
            return web.Response(status=400, text=str(exc))
        except Exception as exc:  # noqa: BLE001
            return web.Response(status=500, text=str(exc))
        return web.json_response(result)

    @commands.command(name="subscribe")
    @commands.guild_only()
    async def subscribe(self, ctx: commands.Context) -> None:
        view = _stripe_link_view(WEBSITE_REGISTER_URL, label="Register")
        try:
            await ctx.author.send(
                "Register on the website to become a PLAYER. Membership is **$39.99 per week**.",
                view=view,
            )
            await ctx.reply("I sent you a DM with the registration link.", mention_author=False)
        except Exception:
            await ctx.reply(
                "I could not DM you. Use the button below:",
                view=view,
                mention_author=False,
            )

    @commands.command(name="post_subscribe_panel")
    @commands.has_role("ADMIN")
    @commands.guild_only()
    async def post_subscribe_panel(self, ctx: commands.Context) -> None:
        """ADMIN: post Subscribe and Manage panels in their separate channels."""
        sub, manage = await refresh_billing_panels(ctx.guild, self.bot)
        parts: list[str] = []
        if sub:
            parts.append(f"Subscribe → {sub.mention}")
        if manage:
            parts.append(f"Manage → {manage.mention}")
        if parts:
            await ctx.send("Posted: " + " · ".join(parts), delete_after=20)
        else:
            await ctx.send(
                "Could not post panels — check Stripe env vars and that "
                "#subscribe (or #𝐏𝐋𝐀𝐘𝐄𝐑) and #manage-subscription channels exist.",
                delete_after=20,
            )

    @commands.command(name="manage_subscription")
    @commands.guild_only()
    async def manage_subscription(self, ctx: commands.Context) -> None:
        subscription = database.get_subscription(ctx.author.id)
        customer_id = subscription.get("stripe_customer_id") if subscription else None
        if not customer_id:
            await ctx.reply("I could not find an active Stripe customer record for you.", mention_author=False)
            return
        try:
            url = await asyncio.to_thread(create_billing_portal_session, customer_id)
        except StripeCustomerMissing:
            await ctx.reply(_missing_billing_message(), mention_author=False)
            return
        except StripeClientError as exc:
            await ctx.reply(f"Stripe billing portal is not configured yet: {exc}", mention_author=False)
            return
        try:
            await ctx.author.send(f"Manage your subscription here: {url}")
            await ctx.reply("I sent you a private subscription management link.", mention_author=False)
        except Exception:
            await ctx.reply(f"I could not DM you. Manage your subscription here: {url}", mention_author=False)

    @commands.command(name="resync_subscription")
    @commands.has_role("ADMIN")
    @commands.guild_only()
    async def resync_subscription(self, ctx: commands.Context, member: discord.Member) -> None:
        """ADMIN: re-apply PLAYER role from the stored subscription status."""
        sub = database.get_subscription(member.id)
        if not sub:
            await ctx.reply(f"No subscription record for {member.mention}.", mention_author=False)
            return
        active = sub.get("status") in ACTIVE_STATUSES
        await self._set_player_role(member.id, active, reason="admin_resync")
        await ctx.reply(
            f"{member.mention} status `{sub.get('status')}` → PLAYER active `{active}`.",
            mention_author=False,
        )

    @commands.command(name="stripe_events")
    @commands.has_role("ADMIN")
    @commands.guild_only()
    async def stripe_events(self, ctx: commands.Context, limit: int = 10) -> None:
        """ADMIN: show recent Stripe webhook events and their processing result."""
        try:
            rows = await asyncio.to_thread(database.recent_stripe_events, min(max(limit, 1), 25))
        except Exception as exc:  # noqa: BLE001
            await ctx.reply(f"Could not read events: {exc}", mention_author=False)
            return
        if not rows:
            await ctx.reply("No Stripe events recorded yet.", mention_author=False)
            return
        lines = []
        for r in rows:
            flag = "ok" if r.get("processed") else ("ERR" if r.get("error") else "pending")
            lines.append(
                f"`{r.get('received_at','')[:19]}` {r.get('type')} → {flag}"
                + (f" <@{r['discord_id']}>" if r.get("discord_id") else "")
                + (f" status=`{r.get('status')}`" if r.get("status") else "")
            )
        embed = discord.Embed(
            title="Recent Stripe events",
            description="\n".join(lines)[:4000],
            color=discord.Color.blurple(),
        )
        await ctx.reply(embed=embed, mention_author=False)

    @commands.command(name="subscription_status")
    @commands.guild_only()
    async def subscription_status(self, ctx: commands.Context) -> None:
        subscription = database.get_subscription(ctx.author.id)
        if not subscription:
            await ctx.reply("No subscription record found.", mention_author=False)
            return
        status = subscription.get("status") or "unknown"
        period_end = subscription.get("current_period_end") or "unknown"
        await ctx.reply(
            f"Subscription status: `{status}`\nCurrent paid period ends: `{period_end}`",
            mention_author=False,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(BillingCog(bot))
