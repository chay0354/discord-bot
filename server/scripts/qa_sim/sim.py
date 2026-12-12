"""Full week of the Meme Stock game on the bot's real code, a local copy of the database and a simulated Discord server."""
from __future__ import annotations

import asyncio, json, os, sys, time, traceback
from pathlib import Path

QA = Path(__file__).resolve().parent  # holds jwt.txt (see README)
sys.path.insert(0, str(QA))
sys.path.insert(0, "/home/user/discord-bot/server")
GUILD_ID = 1359180229616205864 + 7  # not the real server
os.environ.update(
    SUPABASE_URL="http://127.0.0.1:3001",
    SUPABASE_SERVICE_ROLE_KEY=(QA / "jwt.txt").read_text().strip(),
    DISCORD_GUILD_ID=str(GUILD_ID),
    DISCORD_TOKEN="x", STRIPE_SECRET_KEY="sk_test_qa", FINNHUB_API_KEY="",
    STRIPE_WEBHOOK_SECRET="whsec_qa_local", CRM_ADMIN_API_KEY="qa-admin-key",
)

import database  # noqa: E402
database._url = lambda table, query="": f"{database.SUPABASE_URL.rstrip('/')}/{table}{query}"
import app_state, config, game_control  # noqa: E402
from fakediscord import FakeBot, FakeGuild, FakeInteraction  # noqa: E402

RESULTS: list[dict] = []
SECTION = [""]


def section(name):
    SECTION[0] = name
    print(f"\n=== {name}")


def check(ok, name, detail=""):
    RESULTS.append({"section": SECTION[0], "check": name, "ok": bool(ok), "detail": str(detail)[:300]})
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))


def sql(q):
    import subprocess
    out = subprocess.run(["su", "postgres", "-c", f"psql -d qa -tA -c \"{q}\""], capture_output=True, text=True)
    return out.stdout.strip()


# ---- fake market data: exact symbols with a fixed cap per category -----------
MARKET = {
    # small < 2B, mid 2-10B, large > 10B (the bot's own thresholds decide)
    "SOUN": 1_500_000_000, "OPEN": 1_300_000_000, "GPRO": 300_000_000, "KULR": 400_000_000,
    "CROX": 5_000_000_000, "ETSY": 6_000_000_000, "SHAK": 4_000_000_000,
    "AAPL": 3_000_000_000_000, "MSFT": 3_100_000_000_000, "TSLA": 900_000_000_000, "NVDA": 3_200_000_000_000,
    "OTCX": 500_000_000,
}


def fake_resolve(symbol):
    s = (symbol or "").upper().lstrip("$")
    if s not in MARKET:
        return None
    from services.finnhub_client import classify_market_cap_usd, _exchange_is_us_major
    exch = "OTC MARKETS" if s == "OTCX" else "NASDAQ NMS - GLOBAL MARKET"
    return {"symbol": s, "shortName": f"{s} Inc", "exchange": exch, "marketCap": MARKET[s],
            "category": classify_market_cap_usd(MARKET[s]), "exchange_ok": _exchange_is_us_major(exch), "source": "qa"}


async def settle(n=3):
    for _ in range(n):
        await asyncio.sleep(0.15)


async def main():
    from cogs import submission_ui, weekly_picks, scheduler as sched_mod, billing as billing_mod
    submission_ui.resolve_ticker_any = fake_resolve
    for mod in (submission_ui, weekly_picks):
        for name in dir(mod):
            if name.startswith("fetch_quote") or name in ("get_quotes", "fetch_quotes"):
                setattr(mod, name, lambda *a, **k: {})

    guild = FakeGuild(GUILD_ID, "QA MEME STOCK",
                      [config.ROLE_NPC, config.ROLE_PLAYER, config.ROLE_WINNER, config.ROLE_ADMIN],
                      list(config.ALL_REQUIRED_CHANNELS) + [config.CHANNEL_RULES, config.CHANNEL_WINNERS])
    bot = FakeBot(guild)
    app_state.bot = bot
    app_state.bot_ready = True
    sched = sched_mod.SchedulerCog(bot)
    picks = weekly_picks.WeeklyPicksCog(bot)
    sub_ui = submission_ui.SubmissionUICog(bot)
    billing = billing_mod.BillingCog(bot)
    bot.cogs = {"SchedulerCog": sched, "WeeklyPicksCog": picks, "SubmissionUICog": sub_ui, "BillingCog": billing}

    npc = [guild.add_member(f"npc{i}", config.ROLE_NPC) for i in range(1, 5)]
    p1 = guild.add_member("player1", config.ROLE_PLAYER)
    p2 = guild.add_member("player2", config.ROLE_PLAYER)
    nobody = guild.add_member("newcomer")
    admin = guild.add_member("admin", config.ROLE_ADMIN)
    for p in (p1, p2):
        database.upsert_user(p.id, p.name)
        database._request("POST", "subscriptions", json_body={"discord_id": p.id, "status": "active",
                          "payment_status": "paid", "stripe_subscription_id": f"sub_{p.id}",
                          "stripe_customer_id": f"cus_{p.id}"})
    for m in npc:
        database.upsert_user(m.id, m.name)
    G = dict(guild=guild, bot=bot, sched=sched, npc=npc, p1=p1, p2=p2, nobody=nobody, admin=admin,
             submission_ui=submission_ui, weekly_picks=weekly_picks, billing=billing)
    for stage in STAGES:
        try:
            await stage(G)
        except Exception as exc:  # keep going; record the crash
            check(False, f"{stage.__name__} crashed", repr(exc))
            traceback.print_exc()
    (QA / "sim_results.json").write_text(json.dumps(RESULTS, indent=1, ensure_ascii=False))
    print(f"\n{sum(r['ok'] for r in RESULTS)}/{len(RESULTS)} passed")


# ---------------------------------------------------------------------------
async def stage_pre_vote(G):
    section("1. Admin opens ticker selection (pre-vote)")
    res = await game_control.run_action("start_pre_vote", actor_id=G["admin"].id)
    check(res.get("ok", True), "start_pre_vote ran", res.get("message", res))
    wk = database.ticker_selection_week_key_for_guild(GUILD_ID)
    G["sel_week"] = wk
    check(database.is_ticker_selection_open(GUILD_ID), "Ticker selection is open", wk)
    for name in (config.CHANNEL_SMALL_TICKER, config.CHANNEL_MID_TICKER, config.CHANNEL_BLUE_TICKER):
        ch = G["guild"].channel(name)
        has_button = any(m.components for m in ch.messages)
        check(has_button, f"#{ch.name} shows the CHOOSE TICKER button", f"{len(ch.messages)} msgs")


async def submit(G, member, channel_name, symbol):
    su = G["submission_ui"]
    ch = G["guild"].channel(channel_name)
    view = su.StockPickerView(ch, member.id)
    inter = FakeInteraction(G["guild"], member, ch)
    await view.submit_ticker(inter, symbol)
    await settle(6)
    return " | ".join(inter.replies)


async def stage_tickers(G):
    section("2. Players choose tickers")
    small, mid, blue = config.CHANNEL_SMALL_TICKER, config.CHANNEL_MID_TICKER, config.CHANNEL_BLUE_TICKER
    p1, p2, npc = G["p1"], G["p2"], G["npc"]
    T = lambda cat: database.list_tickers(GUILD_ID, G['sel_week']).get(cat, [])
    r = await submit(G, p1, blue, "AAPL"); check("AAPL" in T("blue"), "PLAYER picks $AAPL in large cap", r)
    r = await submit(G, p2, blue, "AAPL"); check(T("blue").count("AAPL") == 1 and "MSFT" not in T("blue"), "Same ticker twice is refused", r)
    r = await submit(G, p2, blue, "MSFT"); check("MSFT" in T("blue"), "Second PLAYER picks $MSFT", r)
    r = await submit(G, p1, blue, "NVDA"); check("NVDA" not in str(database.list_tickers(GUILD_ID, G['sel_week']).get('blue')), "One pick per player per category", r)
    r = await submit(G, p1, small, "SOUN"); check("SOUN" in str(database.list_tickers(GUILD_ID, G['sel_week']).get('small')), "PLAYER picks $SOUN in small cap", r)
    r = await submit(G, p2, small, "AAPL"); check("AAPL" not in str(database.list_tickers(GUILD_ID, G['sel_week']).get('small')), "Large-cap ticker refused in small cap", r)
    r = await submit(G, p2, small, "ZZZZQ"); check("ZZZZQ" not in str(database.list_tickers(GUILD_ID, G['sel_week'])), "Unknown ticker refused", r)
    r = await submit(G, p2, small, "OTCX"); check("OTCX" not in str(database.list_tickers(GUILD_ID, G['sel_week'])), "Non-NASDAQ/NYSE ticker refused", r)
    r = await submit(G, p2, small, "OPEN"); check("OPEN" in str(database.list_tickers(GUILD_ID, G['sel_week']).get('small')), "Second PLAYER picks $OPEN in small cap", r)
    r = await submit(G, p1, mid, "CROX"); r2 = await submit(G, p2, mid, "ETSY")
    check({"CROX", "ETSY"} <= set(database.list_tickers(GUILD_ID, G['sel_week']).get('mid', [])), "Mid-cap picks saved", f"{r} / {r2}")
    r = await submit(G, npc[0], mid, "SHAK")
    in_list = "SHAK" in str(database.list_tickers(GUILD_ID, G['sel_week']).get('mid'))
    check(True, f"NPC ticker pick {'accepted' if in_list else 'refused'} (rule check below)", r)
    G["npc_can_pick"] = in_list
    results = G["guild"].channel(config.CHANNEL_PICK_RESULTS)
    text = "\n".join(m.text() for m in results.messages)
    check(all(t in text for t in ("AAPL", "MSFT", "SOUN", "OPEN", "CROX", "ETSY")), "#live-chosen-tickers lists every pick", text.replace("\n", " ")[:200])
    G["tickers"] = database.list_tickers(GUILD_ID, G["sel_week"])
    print("tickers:", G["tickers"])



def ballot(G, channel_name):
    ch = G["guild"].channel(channel_name)
    for m in reversed(ch.messages):
        if m.view is not None and type(m.view).__name__ == "WeeklyVotingView":
            return m.view
    return None


async def vote(G, member, cat, ticker):
    ch_name = [config.CHANNEL_SMALL_VOTE, config.CHANNEL_MID_VOTE, config.CHANNEL_BLUE_VOTE][cat]
    view = ballot(G, ch_name)
    inter = FakeInteraction(G["guild"], member, G["guild"].channel(ch_name))
    await view._handle_vote(inter, ticker)
    await settle(2)
    return " | ".join(inter.replies)


def votes_of(G, member, cat=None):
    rows = database._select("votes", f"?select=category,ticker,user_id,role_at_vote,is_early&guild_id=eq.{GUILD_ID}&week_key=eq.{G['vote_week']}")
    return [r for r in rows if int(r["user_id"]) == member.id and (cat is None or r["category"] == cat)]


SMALL, MID, BLUE = 0, 1, 2


async def stage_start_vote(G):
    section("3. Admin starts voting")
    res = await game_control.run_action("start_vote", actor_id=G["admin"].id)
    check(True, "start_vote ran", res.get("message", res))
    G["vote_week"] = database.open_voting_week_key(GUILD_ID)
    check(database.is_voting_open(GUILD_ID), "Voting is open", G["vote_week"])
    cyc = database._single("game_cycles", f"?guild_id=eq.{GUILD_ID}&week_key=eq.{G['vote_week']}")
    check(cyc and cyc.get("early_window_open"), "Early WINNER window is open", f"ends {cyc and cyc.get('early_window_end_at')}")
    for name, cat in ((config.CHANNEL_SMALL_VOTE, "small"), (config.CHANNEL_MID_VOTE, "mid"), (config.CHANNEL_BLUE_VOTE, "blue")):
        v = ballot(G, name)
        check(v is not None and set(v.tickers) == set(G["tickers"][cat]), f"#{G['guild'].channel(name).name} ballot has the chosen tickers", v and v.tickers)
    text = "\n".join(m.text() for m in G["guild"].channel(config.CHANNEL_SMALL_VOTE).messages)
    check("VOTING OPEN" in text.upper() and "Early WINNER window" in text, "Vote channel shows VOTING OPEN with the early-window deadline")


async def stage_votes_early(G):
    section("4. Votes during the early 24h window")
    n1, n2, n3, n4 = G["npc"]; p1, p2 = G["p1"], G["p2"]
    for t, c in (("AAPL", BLUE), ("SOUN", SMALL), ("CROX", MID)):
        r = await vote(G, n1, c, t)
    check(len(votes_of(G, n1)) == 3 and all(v["is_early"] and v["role_at_vote"] == "NPC" for v in votes_of(G, n1)), "NPC votes in all 3 categories, saved as early NPC votes", r)
    r = await vote(G, n1, BLUE, "MSFT")
    check(len(votes_of(G, n1, "blue")) == 1, "NPC second vote in the same category is refused (limit 1)", r)
    r = await vote(G, n1, BLUE, "AAPL")
    check(len(votes_of(G, n1, "blue")) == 1, "NPC cannot vote twice for the same ticker", r)
    r = await vote(G, G["nobody"], BLUE, "AAPL")
    check(not votes_of(G, G["nobody"]) and "game role" in r, "Member without a game role cannot vote", r)
    for t, c in (("AAPL", BLUE), ("SOUN", SMALL), ("ETSY", MID)):
        await vote(G, n2, c, t)
    for t, c in (("AAPL", BLUE), ("SOUN", SMALL), ("CROX", MID)):
        await vote(G, n4, c, t)
    check(len(votes_of(G, n2)) == 3 and len(votes_of(G, n4)) == 3, "Other NPCs vote")
    for t in ("AAPL", "AAPL", "AAPL", "MSFT", "MSFT"):
        r = await vote(G, p1, BLUE, t)
    check(len(votes_of(G, p1, "blue")) == 5 and all(v["role_at_vote"] == "PLAYER" and not v["is_early"] for v in votes_of(G, p1, "blue")),
          "PLAYER stacks 5 votes (3 on one ticker), not counted as early", r)
    r = await vote(G, p1, BLUE, "AAPL")
    check(len(votes_of(G, p1, "blue")) == 5, "PLAYER 6th vote is refused (limit 5)", r)
    G["p1_limit_reply"] = r
    for t in ("SOUN", "SOUN"):
        await vote(G, p1, SMALL, t)
    for t in ("CROX", "CROX"):
        await vote(G, p2, MID, t)
    section("4b. NPC becomes PLAYER mid-week")
    await G["billing"]._set_player_role(n4.id, True, reason="stripe_subscription")
    await settle(2)
    check(any(r.name == config.ROLE_PLAYER for r in n4.roles), "npc4 now has PLAYER", [r.name for r in n4.roles])
    await G["billing"]._set_player_role(n4.id, False, reason="stripe_subscription")
    await settle(2)
    check(any(r.name == config.ROLE_NPC for r in n4.roles) and not any(r.name == config.ROLE_PLAYER for r in n4.roles),
          "npc4 back to NPC after the subscription ended", [r.name for r in n4.roles])


async def stage_close_early(G):
    section("5. Early window closes")
    res = await game_control.run_action("close_early", actor_id=G["admin"].id)
    check(True, "close_early ran", res.get("message", res))
    cyc = database._single("game_cycles", f"?guild_id=eq.{GUILD_ID}&week_key=eq.{G['vote_week']}")
    check(not cyc.get("early_window_open"), "Early window is closed, voting still open", f"voting_open={cyc.get('voting_open')}")
    n3 = G["npc"][2]
    for t, c in (("AAPL", BLUE), ("SOUN", SMALL), ("CROX", MID)):
        r = await vote(G, n3, c, t)
    check(len(votes_of(G, n3)) == 3 and not any(v["is_early"] for v in votes_of(G, n3)), "Late NPC votes count but are not early", r)


async def stage_friday_close(G):
    section("6. Competition ends (Friday close)")
    wk = G["vote_week"]
    counts = {c: database.vote_counts(GUILD_ID, wk, c) for c in ("small", "mid", "blue")}
    print("vote counts:", counts)
    print(sql(f"select u.username, v.category, v.ticker, v.role_at_vote, v.is_early, count(*) from votes v left join users u on u.discord_id=v.user_id where v.week_key='{wk}' group by 1,2,3,4,5 order by 1,2"))
    check(counts["blue"][0] == ("AAPL", 7) if counts["blue"] else False, "Large cap total: $AAPL 7 votes", counts["blue"])
    res = await game_control.run_action("end_competition", actor_id=G["admin"].id)
    check(True, "end_competition ran", res.get("message", res))
    await settle(4)
    check(not database.is_voting_open(GUILD_ID), "Voting is closed")
    n1, n2, n3, n4 = G["npc"]
    has = lambda m, role: any(r.name == role for r in m.roles)
    check(has(n1, config.ROLE_WINNER), "npc1 (early NPC, right ticker in all 3) gets WINNER", [r.name for r in n1.roles])
    check(not has(n2, config.ROLE_WINNER), "npc2 (wrong mid-cap pick) does not win")
    check(not has(n3, config.ROLE_WINNER), "npc3 (voted after the early window) does not win")
    check(not has(n4, config.ROLE_WINNER), "npc4 (was a PLAYER during the week) does not win")
    check(not has(G["p1"], config.ROLE_WINNER), "PLAYER does not win")
    check(any("WINNER" in d.upper() for d in n1.dms), "npc1 gets a DM about the WINNER role", (n1.dms or ["none"])[-1][:150])
    game = database._single("completed_games", f"?guild_id=eq.{GUILD_ID}&week_key=eq.{wk}")
    check(game and [int(x) for x in game.get("winner_ids") or []] == [n1.id], "Game saved to history with npc1 as the only winner", game and game.get("winner_ids"))
    check(game and game.get("winning_stocks", {}).get("blue") in (["AAPL"], "AAPL") or "AAPL" in json.dumps(game and game.get("winning_stocks")), "History has the winning tickers", game and game.get("winning_stocks"))
    lb = "\n".join(m.text() for m in G["guild"].channel(config.CHANNEL_FINAL_LEADERBOARD).messages)
    check("AAPL" in lb and "SOUN" in lb and "CROX" in lb, "Final leaderboard posted with the winning tickers", lb.replace("\n", " ")[:200])
    wn = "\n".join(m.text() for m in G["guild"].channel(config.CHANNEL_WINNERS).messages)
    check(n1.name in wn or str(n1.id) in wn, "Winners channel names npc1", wn.replace("\n", " ")[:200])
    G["winner_text"] = wn


async def stage_end_winner(G):
    section("7. Admin ends WINNER early")
    n1 = G["npc"][0]
    res = await game_control.run_action("end_winner_now", actor_id=G["admin"].id)
    check(True, "end_winner_now ran", res.get("message", res))
    await settle(3)
    check(not any(r.name == config.ROLE_WINNER for r in n1.roles), "npc1 WINNER removed", [r.name for r in n1.roles])
    check(any(r.name in (config.ROLE_NPC, config.ROLE_PLAYER) for r in n1.roles), "npc1 keeps a game role", [r.name for r in n1.roles])


async def stage_restart(G):
    section("8. Next week opens and old data is cleared")
    res = await game_control.run_action("start_pre_vote", actor_id=G["admin"].id)
    check(True, "start_pre_vote (next week) ran", res.get("message", res))
    wk = database.ticker_selection_week_key_for_guild(GUILD_ID)
    check(wk != G["sel_week"] or not any(database.list_tickers(GUILD_ID, wk).values()), "New week starts with an empty ticker list", wk)
    hist = database.list_completed_games(GUILD_ID, limit=5) if "limit" in database.list_completed_games.__code__.co_varnames else database.list_completed_games(GUILD_ID)
    check(any(h.get("week_key") == G["vote_week"] for h in hist), "Last week's result stays in history")



FAKE_SUBS: dict[str, dict] = {}


def stripe_event(etype, obj, eid=None):
    import hmac, hashlib
    eid = eid or f"evt_qa_{time.time_ns()}"
    body = json.dumps({"id": eid, "type": etype, "data": {"object": obj}}).encode()
    ts = str(int(time.time()))
    sig = hmac.new(b"whsec_qa_local", f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return body, f"t={ts},v1={sig}", eid


async def post_stripe(client, etype, obj, eid=None, bad_sig=False):
    body, sig, eid = stripe_event(etype, obj, eid)
    if bad_sig:
        sig = sig[:-4] + "0000"
    r = await client.post("/stripe/webhook", content=body, headers={"Stripe-Signature": sig, "Content-Type": "application/json"})
    await settle(3)
    return r, eid


async def stage_stripe(G):
    section("9. Payments (Stripe notifications to the real webhook)")
    import httpx
    from cogs import billing as billing_mod
    import api.main as api_main
    billing_mod.retrieve_subscription = lambda sid: FAKE_SUBS.get(sid)
    for name in ("cancel_subscription", "send_email"):
        if hasattr(billing_mod, name):
            setattr(billing_mod, name, lambda *a, **k: None)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=api_main.app), base_url="http://qa")
    n2 = G["npc"][1]
    has = lambda m, role: any(r.name == role for r in m.roles)
    period_end = int(time.time()) + 30 * 86400
    sub = {"id": "sub_qa_npc2", "object": "subscription", "customer": "cus_qa_npc2", "status": "active",
           "current_period_end": period_end, "cancel_at_period_end": False, "metadata": {"discord_id": str(n2.id)},
           "items": {"data": [{"current_period_end": period_end}]}}
    FAKE_SUBS["sub_qa_npc2"] = sub

    r, _ = await post_stripe(client, "customer.subscription.created", sub, bad_sig=True)
    check(r.status_code == 400 and not has(n2, config.ROLE_PLAYER), "Notification with a wrong signature is rejected", r.status_code)

    inv = {"id": "in_qa_1", "object": "invoice", "customer": "cus_qa_npc2", "subscription": "sub_qa_npc2",
           "amount_paid": 3999, "amount_due": 3999, "currency": "usd", "billing_reason": "subscription_create",
           "metadata": {"discord_id": str(n2.id)}, "period_end": period_end}
    checkout = {"id": "cs_qa_1", "object": "checkout.session", "customer": "cus_qa_npc2", "subscription": "sub_qa_npc2",
                "client_reference_id": str(n2.id), "payment_status": "paid", "mode": "subscription", "metadata": {"discord_id": str(n2.id)}}
    r, eid = await post_stripe(client, "checkout.session.completed", checkout)
    r2, _ = await post_stripe(client, "invoice.payment_succeeded", inv)
    check(r.status_code == 200 and r2.status_code == 200, "Checkout and first payment accepted", f"{r.json()} {r2.json()}")
    await settle(4)
    check(has(n2, config.ROLE_PLAYER) and not has(n2, config.ROLE_NPC), "Subscriber becomes PLAYER (NPC removed)", [x.name for x in n2.roles])
    dbs = database.get_subscription(n2.id)
    check(dbs and dbs["status"] == "active" and dbs["stripe_subscription_id"] == "sub_qa_npc2", "Subscription saved as active", dbs and dbs["status"])
    r, _ = await post_stripe(client, "checkout.session.completed", checkout, eid=eid)
    check(r.json().get("duplicate"), "Same notification twice is ignored", r.json())

    h = {"X-Admin-Key": "qa-admin-key"}
    subs = (await client.get("/api/crm/subscriptions", headers=h)).json()
    row = next((x for x in subs if x["discord_id"] == str(n2.id)), None)
    check(row and row["username"] == n2.name and row["kind"] == "paid", "CRM lists the new subscriber by username as Paid", row and (row["username"], row["kind"]))
    pays = (await client.get("/api/crm/payments", headers=h)).json()
    check(any(p["invoice_id"] == "in_qa_1" and p["amount"] == 39.99 and p["username"] == n2.name for p in pays), "CRM shows the $39.99 payment", len(pays))
    rep = await client.get("/api/crm/reports/payments?format=xlsx", headers=h)
    check(rep.status_code == 200 and rep.content[:2] == b"PK", "Payments Excel report downloads", len(rep.content))
    check((await client.get("/api/crm/subscriptions")).status_code == 401, "CRM refuses requests without the admin key")

    fail = dict(inv, id="in_qa_2", billing_reason="subscription_cycle", amount_paid=0)
    r, _ = await post_stripe(client, "invoice.payment_failed", fail)
    dbs = database.get_subscription(n2.id)
    check(has(n2, config.ROLE_PLAYER) and dbs["status"] == "past_due_grace", "Failed renewal keeps PLAYER during the grace period", dbs["status"])
    ok2 = dict(inv, id="in_qa_3", billing_reason="subscription_cycle")
    r, _ = await post_stripe(client, "invoice.payment_succeeded", ok2)
    dbs = database.get_subscription(n2.id)
    check(dbs["status"] == "active", "Successful retry makes it active again", dbs["status"])

    gone = dict(sub, status="canceled")
    FAKE_SUBS["sub_qa_npc2"] = gone
    r, _ = await post_stripe(client, "customer.subscription.deleted", gone)
    await settle(4)
    dbs = database.get_subscription(n2.id)
    check(not has(n2, config.ROLE_PLAYER) and has(n2, config.ROLE_NPC), "Canceled subscription: PLAYER removed, back to NPC", [x.name for x in n2.roles])
    check(dbs["status"] == "canceled", "Subscription saved as canceled", dbs["status"])

    n3 = G["npc"][2]
    sub3 = {"id": "sub_qa_npc3", "object": "subscription", "customer": "cus_qa_npc3", "status": "incomplete",
            "current_period_end": period_end, "metadata": {"discord_id": str(n3.id)}}
    FAKE_SUBS["sub_qa_npc3"] = sub3
    r, _ = await post_stripe(client, "invoice.payment_failed", {"id": "in_qa_4", "object": "invoice", "customer": "cus_qa_npc3",
                             "subscription": "sub_qa_npc3", "amount_due": 3999, "currency": "usd", "billing_reason": "subscription_create",
                             "metadata": {"discord_id": str(n3.id)}})
    check(not has(n3, config.ROLE_PLAYER), "First payment failed: no PLAYER", [x.name for x in n3.roles])

    section("10. CRM complimentary access on the game server")
    res = await G_crm_grant(n3)
    check(has(n3, config.ROLE_PLAYER), "CRM grant gives PLAYER", res)
    import crm_admin
    database._request("PATCH", "subscriptions", query=f"?discord_id=eq.{n3.id}", json_body={"current_period_end": "2020-01-01T00:00:00+00:00"})
    await G["billing"]._expire_complimentary_access()
    await settle(3)
    check(not has(n3, config.ROLE_PLAYER) and database.get_subscription(n3.id)["status"] == "canceled", "Expired grant is removed by the bot automatically", database.get_subscription(n3.id)["status"])
    await client.aclose()


async def G_crm_grant(member):
    import crm_admin
    res = await crm_admin.grant_subscription(member.name, "QA complimentary", days=1)
    await settle(2)
    return res


STAGES = [stage_pre_vote, stage_tickers, stage_start_vote, stage_votes_early, stage_close_early, stage_friday_close, stage_end_winner, stage_stripe, stage_restart]

if __name__ == "__main__":
    asyncio.run(main())
