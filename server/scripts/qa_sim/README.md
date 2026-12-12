# Full-week game simulation

Runs the bot's real game code for a whole week on a local copy of the database
and a simulated Discord server: ticker selection, voting limits, the early
WINNER window, Friday close and winner selection, WINNER expiry, Stripe
webhooks (signed), CRM complimentary access, and the next week's reset.
Nothing touches the real Discord server, Supabase or Stripe.

## Setup (Linux)

1. Install PostgreSQL 16 and PostgREST 12 (static binary from the PostgREST releases).
2. Create the database: `createdb qa && psql -d qa -f schema.sql` (the schema is a copy of production's tables).
3. Start PostgREST with `db-uri = postgres://authenticator:qa@127.0.0.1:5432/qa`,
   `db-anon-role = service_role`, a `jwt-secret`, and `server-port = 3001`.
4. Put an HS256 JWT signed with that secret and `{"role": "service_role"}` in `jwt.txt` next to `sim.py`.
5. `python3 sim.py` — prints PASS/FAIL per check and writes `sim_results.json`.

Empty the tables between runs: `truncate audit_logs, completed_games, game_cycles, message_state, schedule_state, site_vote_spends, stripe_events, subscriptions, ticker_picks, users, votes, winners`.
