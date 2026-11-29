# FundForge Arena

[![ci](https://github.com/krishbansalofficial/fundforge/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/krishbansalofficial/fundforge/actions/workflows/ci.yml)

**A browser co-op game where two partners keep a fictional $25m hedge fund alive through a crisis, on a server-authoritative engine whose every game can be replayed and verified to the cent.**

**Live: <https://fundforge-arena.vercel.app>** (the API sleeps on the free tier when idle, so the first game may take up to a minute to start).

![Two browser windows side by side, Ana the portfolio manager and Ben the managing partner, playing the same fictional fund on the web desk: a margin call appears, Ana proposes an ALTO sale, Ben co-signs, the order fills, and both debriefs end with Win.](docs/images/s2-two-partners.gif)

*Two partners on the web desk, recorded from the automated Playwright S2 run (`frontend/e2e/s2.spec.ts`) and sped up 4x.*

**Demo video checklist** (to record; nothing is shown until it exists):

- [ ] TODO: 90-second demo GIF: Play solo from the landing page, a timed round, a margin call, the debrief, "Verified and ranked", the public replay re-verifying.
- [x] Deployed: web on Vercel, API on Render, Postgres on Neon.

## What you do

The prime broker recalls a borrowed short, margin terms tighten before a market shock, investors redeem, and the separate management company still has to make payroll. Five rival funds trade in the same market, and their forced selling moves your prices. One partner (portfolio manager) owns exposure; the other (managing partner) owns liquidity; large moves need both signatures on the exact package.

- **Play solo** in one click against a rules-based bot partner (`bot:v1`, not an LLM), no sign-up.
- **Host co-op** and send a six-character join code; your partner joins from any browser.
- **Timed rounds:** start the round timer at 1x, 2x or 4x. The server advances one execution window when it runs out, and pauses itself on new notices, alerts and unsigned packages.
- **Leaderboard:** a finished game is ranked only after the server replays it from its command log. Every ranked game has a public replay page that re-verifies it on demand.
- **Accounts are optional:** sign in with an emailed link to keep a game history and a leaderboard name.

Everything is fictional: invented tickers, no brokerage connection, no real money, no investment advice. A Godot 4 desktop client (3D office, Forge Terminal) plays the same rooms; see [Desktop client](#desktop-client).

## Architecture

```mermaid
flowchart LR
  subgraph Browser
    W[Next.js + TypeScript<br/>landing, lobby, desk,<br/>leaderboard, replay]
  end
  G[Godot 4 desktop client] --> API
  W -- "POST /commands + Idempotency-Key<br/>GET /view (ETag, 304)" --> V[Vercel<br/>/api rewrite]
  V --> API[FastAPI on Render]
  W <-. "WebSocket: version nudges,<br/>reconnect with backoff" .-> API
  CL[Clock loop] -- "logged tick commands" --> API
  API --> ST[Store: one transaction per command<br/>row lock, idempotency, hash chain]
  ST --> S[Session: roles, signatures,<br/>ready, clock, bot seat]
  S --> E[Deterministic engine<br/>Decimal journal, LP series,<br/>margin, rival market]
  ST --> PG[(PostgreSQL / Neon<br/>append-only commands,<br/>balanced journal lines)]
  AR[arena.py: accounts, join codes,<br/>verified results, digest] --> PG
  AR -- "Store.verified: replay before ranking" --> ST
  GH[GitHub Actions cron] -- "weekly digest" --> AR
```

Postgres stores accepted commands and the journal they produced, never mutable game state. A room is rebuilt by replaying its command log against its pinned tape, rules version and hidden market variant, so the same inputs always give the same journal digest.

## Tradeoffs

**Why server-authoritative.** The engine owns fills, balances, fees, margin and score; clients send intents only (`ticket`, `sign`, `ready`). Two partners can never disagree about the books, a modified client cannot invent a fill, and the leaderboard needs no trust in the browser. The cost is a round trip per action (local p95 under 50 ms per command type, `bench/results/2026-11-22-B2-705f6af.json`) and a server that must stay up for play.

**Why deterministic journals.** Every dollar moves through an immutable, balanced, Decimal journal, and every command is hash-chained. Replay is then a complete audit: `verify` re-derives the room and compares results, journal digest, chain head and a SQL trial balance. That gives anti-cheat for free: a result is recorded only if the room verifies, and editing one stored command breaks the chain (tested in `backend/tests/test_arena.py`). The cost is discipline: no wall-clock time or randomness outside the pinned tape, and a rules change pins old rooms to their old rules.

**Why HTTP commands plus a WebSocket, not WebSocket-only.** Commands stay HTTP POSTs with idempotency keys, so retries and double-clicks are safe and each command is one Postgres transaction. The socket only says "the room changed"; if it drops, the desk keeps polling and loses latency, never state.

**Why no Redis.** With several API workers, presence and nudges already fan out through Postgres `LISTEN/NOTIFY` (`presence_bridge.py`). One free instance runs one worker. Redis would add a second stateful service with nothing to coordinate.

**Why numbered SQL migrations, not Alembic.** Ten plain SQL files applied in order under an advisory lock, with append-only triggers and a deferred balance check that an ORM autogenerator would not write. CI applies them to a fresh database on every run.

**Free-tier limits.** Render's free web service sleeps when idle, so the first request after a quiet period waits while it wakes; the landing page is static on Vercel and loads at once. Per-address rate limits are kept in process memory, and the API trusts a player address only from the web app's proxy (shared secret), never a caller's `X-Forwarded-For`. On Render, `/metrics` needs the generated `FUNDFORGE_METRICS_TOKEN`.

## Run locally

Prerequisites: Docker, Python 3.13 with [uv](https://docs.astral.sh/uv/), Node 24.

```bash
docker compose up -d db                      # PostgreSQL on :5432
cd backend && uv sync --python 3.13
DATABASE_URL=postgresql://fundforge:fundforge@127.0.0.1:5432/fundforge \
  uv run uvicorn fundforge.api:app --port 8000   # migrations apply on start; clock loop included
cd ../frontend && npm ci && npm run dev      # http://localhost:3000, /api proxied to :8000
```

Or everything in containers: `docker compose up --build` (web on :3000, API on :8000).

Sign-in links print to the API console unless `FUNDFORGE_SMTP_URL` is set. Run the weekly digest by hand with `cd backend && uv run python -m fundforge.arena digest`.

## Tests

| Suite | Command |
|---|---|
| Backend (pytest, Hypothesis, Postgres races, WebSocket flow) | `cd backend && DATABASE_URL=postgresql://fundforge:fundforge@127.0.0.1:5432/fundforge uv run pytest -q` |
| Lint and types | `cd backend && uv run ruff check && uv run mypy src` |
| Web unit tests and types | `cd frontend && npm test && npx tsc --noEmit` |
| End to end (Playwright + axe) | start the API on :8011 with `FUNDFORGE_CLOCK=0 FUNDFORGE_TEST_VARIANTS=1 FUNDFORGE_ROOMS_PER_IP=200`, then `cd frontend && npm run build && npx next start -p 3011 & npm run e2e` |
| ML package | `cd ml && uv run pytest -q` |

`frontend/e2e/arena.spec.ts` covers the product path: create a lobby, join with the code in a second browser, play a round together, run the timer over a live socket, finish a game, see it verified and ranked, re-verify the public replay and open the leaderboard. CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs every suite, the Playwright specs against a real API and Postgres, a production-stack smoke test, the Godot tests and desktop exports, and JS size budgets.

## Deploy (free tier)

API on Render (free web service), database on Neon (free Postgres), web on Vercel (Hobby). Nothing here is deployed by CI.

1. **Neon:** create a project and copy its connection string (it ends in `?sslmode=require`).
2. **Render:** New > Blueprint, select this repository; `render.yaml` defines `fundforge-api`. Set `DATABASE_URL` to the Neon string and `FUNDFORGE_PROXY_SECRET` to a random value (`openssl rand -hex 32`). Leave `FUNDFORGE_PUBLIC_URL` and `CORS_ORIGINS` for step 4. Deploy, then check `https://<api>.onrender.com/api/ready` returns `{"ok":true}` (migrations run on first start).
3. **Vercel:** New Project > import this repository, Root Directory `frontend`. Environment variables: `API_URL=https://<api>.onrender.com` (the `/api` rewrite target), `NEXT_PUBLIC_API_ORIGIN=https://<api>.onrender.com` (Vercel cannot proxy WebSockets, so the socket connects to Render directly), `SITE_URL=https://<web>.vercel.app`, and the same `FUNDFORGE_PROXY_SECRET` (server-side only; it lets rate limits see players instead of Vercel's proxy). Deploy.
4. **Back on Render:** set `FUNDFORGE_PUBLIC_URL` and `CORS_ORIGINS` to `https://<web>.vercel.app` and redeploy.
5. **Optional:** `SENTRY_DSN` on Render and `NEXT_PUBLIC_SENTRY_DSN` on Vercel (Sentry free tier; headers, bodies and URL fragments are stripped). `FUNDFORGE_SMTP_URL=smtp://user:pass@host:587` and `FUNDFORGE_MAIL_FROM` for real sign-in emails. For the weekly digest, add repository secrets `DIGEST_DATABASE_URL` and `FUNDFORGE_SMTP_URL` (it never runs without SMTP, so no address is printed into public Actions logs) and the variable `FUNDFORGE_PUBLIC_URL`.
6. **Smoke test:** open the Vercel URL, press **Play solo**, and check the desk shows "Live" under the round timer.

A single-VM alternative with Caddy TLS, unpublished Postgres and nightly verified backups is in `deploy/` (`compose.prod.yaml`, `release.sh`).

## Desktop client

`game/` is a Godot 4.7 client for the same API: a 3D office and city (Kenney CC0 models), live partner avatars, and the **Forge Terminal**, a keyboard workstation with market monitor, charts, P&L, financing, deadlines, news search, stress tests and a four-panel view.

![Forge Terminal four-panel view on day 18](docs/images/forge-terminal-panels.png)

Run it with `godot --headless --path game --editor --import && godot --path game` against a local API. `scripts/export_game.sh` builds Linux and Windows executables (CI exports and boots them); a web export would need the Compatibility renderer and is not built.

## Repository map

| Path | Contents |
|---|---|
| `backend/src/fundforge/` | Engine, journal, LP series, execution, compliance, rival market, governance, bot, store, API, `arena.py` (accounts, join codes, results, digest), SQL migrations |
| `backend/tests/` | pytest and Hypothesis suites, goldens, Postgres race, tamper and WebSocket tests |
| `frontend/` | Next.js + TypeScript (Tailwind with a `tw:` prefix): landing and lobby, desk, terminal, leaderboard, replay, sign-in; Playwright specs in `e2e/` |
| `game/` | Godot 4 desktop client and its tests |
| `ml/` | Models that advise or play a disclosed bot seat; never imported by the engine. See [`ml/README.md`](ml/README.md) |
| `fixtures/` | Scenario tapes (Case1, campaign, Case2) |
| `render.yaml`, `deploy/` | Free-tier blueprint; single-VM production stack and smoke test |

## Status and limitations

A playable vertical slice, not a finished game. Case1 (days 12-21), its overlays, the three-chapter `campaign-v1` and Case2 are playable; the full 60-day, six-chapter campaign is not built. No recorded human playtest yet. Join codes and rate limits are per process, which suits the single free instance. Seat tokens live in the tab's session storage, so a closed tab cannot rejoin a guest seat.

Licensed under the [MIT License](LICENSE). Third-party 3D assets keep their own CC0 licence files.
