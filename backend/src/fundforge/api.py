"""HTTP API. Players poll /view; every mutation goes through POST /commands with an Idempotency-Key."""

import asyncio
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import arena, presence_bridge
from . import presence as presence_rules
from .debrief import replay
from .engine import CommandRejected
from .liquidity import STRATEGIES, project
from .observability import REJECTIONS, JsonFormatter, context, init_sentry, request_id
from .presence import hub
from .schemas import (
    COMMAND_TAGS,
    DECIMAL_PATTERN,
    CommandBody,
    Debrief,
    InviteResponse,
    JoinResponse,
    LeaderRow,
    LedgerPage,
    NewRoomResponse,
    Profile,
    ResultDetail,
    Reverify,
    RoomView,
    SessionResponse,
    TerminalView,
)
from .store import (
    GENERATED,
    SCENARIOS,
    KeyReused,
    ReplayDivergence,
    RoomExpired,
    RoomIncompatible,
    Store,
    scenario_variants,
)
from .terminal import snapshot

log = logging.getLogger("fundforge.clock")
access = logging.getLogger("fundforge.http")
REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


def configure_logging() -> None:
    """JSON lines on stderr for every ``fundforge.*`` logger, unless FUNDFORGE_JSON_LOGS=0."""
    root = logging.getLogger("fundforge")
    if os.environ.get("FUNDFORGE_JSON_LOGS", "1") == "1" and not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
        root.setLevel(logging.INFO)
        root.propagate = False


async def clock_loop() -> None:
    """Wall-clock scheduler: logs a tick for every running room whose window is due."""
    while True:
        try:
            for room, version in await asyncio.to_thread(store().due_rooms):
                if await asyncio.to_thread(store().tick, room, version) is not None:
                    hub.nudge(room, version + 1)
        except Exception:  # keep the clock alive; a failed tick is retried next loop
            log.exception("clock loop error")
        await asyncio.sleep(0.25)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    hub.loop = asyncio.get_running_loop()
    task = asyncio.create_task(clock_loop()) if os.environ.get("FUNDFORGE_CLOCK", "1") == "1" else None
    bridge = (asyncio.create_task(presence_bridge.run(DSN, hub)) if WORKERS > 1 else None)
    try:
        yield
    finally:
        for t in (task, bridge):
            if t:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t
        if store.cache_info().currsize:
            await asyncio.to_thread(store().close)
            store.cache_clear()


MAX_BODY_BYTES = int(os.environ.get("FUNDFORGE_MAX_BODY_BYTES", str(64 * 1024)))
ROOMS_PER_IP = int(os.environ.get("FUNDFORGE_ROOMS_PER_IP", "20"))
WORKERS = int(os.environ.get("FUNDFORGE_WORKERS", "1"))  # uvicorn --workers; >1 starts the presence bridge
if not 1 <= WORKERS <= ROOMS_PER_IP:  # each worker gets ROOMS_PER_IP // WORKERS; more workers would loosen the cap
    raise RuntimeError(f"FUNDFORGE_WORKERS must be between 1 and FUNDFORGE_ROOMS_PER_IP ({ROOMS_PER_IP})")
DSN = os.environ.get("DATABASE_URL", "postgresql://fundforge:fundforge@localhost:5432/fundforge")
ROOM_WINDOW_SECONDS = 3600.0
# Test-only: lets end-to-end runs choose the hidden market variant. Never set in production: a player who
# picks the variant knows the future market.
TEST_VARIANTS = os.environ.get("FUNDFORGE_TEST_VARIANTS") == "1"


class BodyLimit:
    """ASGI middleware: refuse request bodies over ``limit`` bytes, declared or streamed (chunked).

    The body is read up to the limit before the app runs (at most ``limit`` bytes are held), then
    replayed; FastAPI would turn an error raised mid-parse into a generic 400.
    """

    def __init__(self, app: Any, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        def too_large() -> JSONResponse:
            return _envelope(413, "body_too_large", f"request body over {self.limit} bytes")

        declared = dict(scope.get("headers", [])).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self.limit):
            await too_large()(scope, receive, send)
            return
        messages, seen = [], 0
        while True:
            message = await receive()
            messages.append(message)
            seen += len(message.get("body", b""))
            if seen > self.limit:
                await too_large()(scope, receive, send)
                return
            if message["type"] != "http.request" or not message.get("more_body"):
                break

        async def replay() -> Any:
            return messages.pop(0) if messages else await receive()

        await self.app(scope, replay, send)


def client_ip(request: Request) -> str:
    """The address per-address limits count. A client-chosen X-Forwarded-For is never trusted: only the web
    app's proxy (frontend/middleware.ts), proving FUNDFORGE_PROXY_SECRET, may name the player's address.
    Anything else is counted by its socket peer, which behind a host's load balancer is the balancer itself
    (a stricter, shared bucket)."""
    secret = os.environ.get("FUNDFORGE_PROXY_SECRET", "")
    given = request.headers.get("x-fundforge-proxy-secret", "")
    forwarded = request.headers.get("x-fundforge-client", "").strip()
    if secret and forwarded and hmac.compare_digest(given.encode(), secret.encode()):
        try:
            return str(ipaddress.ip_address(forwarded))  # a well-formed address or nothing: no invented buckets
        except ValueError:
            pass
    return request.client.host if request.client else "unknown"


class RateLimit:
    """Sliding one-hour window of room creations per client address (one process, in memory)."""

    def __init__(self, per_window: int, window: float = ROOM_WINDOW_SECONDS):
        self.per_window, self.window = per_window, window
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, client: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            for ip in [ip for ip, q in self._hits.items() if not q or q[-1] <= now - self.window]:
                del self._hits[ip]  # forget idle clients so the table stays bounded by recent traffic
            q = self._hits.setdefault(client, deque())
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.per_window:
                return False
            q.append(now)
            return True


# Worker processes share nothing in memory: each gets its share of the per-address limit, so N workers allow at most
# ROOMS_PER_IP in total (fewer if one address's requests land unevenly across workers).
# ponytail: per-process split, move the window into Postgres if uneven routing ever refuses real players.
room_creations = RateLimit(max(1, ROOMS_PER_IP // WORKERS))
# Join attempts per address and hour: with 32^6 codes, guessing a live one at this rate is hopeless.
login_requests = RateLimit(max(1, int(os.environ.get("FUNDFORGE_LOGINS_PER_IP", "10")) // WORKERS))
public_verifies = RateLimit(max(1, 60 // WORKERS))  # a public re-verify replays a whole room
join_attempts = RateLimit(max(1, int(os.environ.get("FUNDFORGE_JOINS_PER_IP", "30")) // WORKERS))

init_sentry()  # before the app exists, so the FastAPI integration instruments it
app = FastAPI(title="FundForge", version="0.1.0", lifespan=lifespan)
app.add_middleware(BodyLimit, limit=MAX_BODY_BYTES)


@app.middleware("http")
async def request_log(request: Request, call_next: Any) -> Response:
    """Tag the request (and every log line it causes) with an id, echo it back and log one access line."""
    given = request.headers.get("x-request-id", "")
    token = request_id.set(given if REQUEST_ID.fullmatch(given) else uuid.uuid4().hex)
    start = time.perf_counter()
    status = 500
    try:
        response: Response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = request_id.get()
        return response
    finally:  # path only: seat tokens travel in headers, never in the logged line
        parts = request.url.path.split("/")
        room = parts[3] if len(parts) > 3 and parts[1:3] == ["api", "rooms"] else None
        access.info("request", extra=context(method=request.method, path=request.url.path, status=status,
                                             ms=round((time.perf_counter() - start) * 1000, 2), room=room))
        request_id.reset(token)
app.add_middleware(CORSMiddleware, allow_origins=os.environ.get("CORS_ORIGINS", "http://localhost:3000").split(","),
                   allow_methods=["GET", "POST"], allow_headers=["Authorization", "Idempotency-Key", "Content-Type"])


CODES = {401: "unauthorized", 404: "not_found", 405: "method_not_allowed", 409: "conflict", 410: "room_expired",
         413: "body_too_large", 422: "rejected", 429: "rate_limited", 503: "unavailable"}


class ApiError(HTTPException):
    """An HTTP error with a stable machine-readable code; clients branch on ``code``, never on wording."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(status, message)
        self.code = code


def _envelope(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    REJECTIONS.labels(code=code).inc()
    # ``detail`` mirrors ``message`` for clients written before the envelope.
    return JSONResponse(status_code=status, content={"code": code, "message": message, "detail": message},
                        headers=headers)


@app.exception_handler(StarletteHTTPException)
async def http_error(_request: Request, error: StarletteHTTPException) -> JSONResponse:
    code = getattr(error, "code", None) or CODES.get(error.status_code, "error")
    return _envelope(error.status_code, code, str(error.detail), getattr(error, "headers", None))


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
    """Malformed input gets the same envelope as every other error, with the first problem spelled out."""
    first = error.errors()[0] if error.errors() else {}
    loc = [str(x) for x in first.get("loc", ()) if x != "body"]
    if loc and loc[0] in COMMAND_TAGS:  # the command type is already known; the field path is what matters
        loc = loc[1:]
    kind, ctx = first.get("type", ""), first.get("ctx") or {}
    if kind == "string_pattern_mismatch" and ctx.get("pattern") == DECIMAL_PATTERN:
        msg = 'must be a plain decimal number sent as a string, such as "95.25"'
    elif kind == "union_tag_invalid":
        msg = f"unknown command type {ctx.get('tag')!r}"
    elif kind == "union_tag_not_found":
        msg = "command type required"
    else:
        msg = str(first.get("msg", "invalid request"))
    where = ".".join(loc)
    message = f"{where}: {msg}" if where else msg
    code = "invalid_command" if request.url.path.endswith("/commands") else "invalid_request"
    return _envelope(422, code, message)


@app.exception_handler(RoomExpired)
async def expired_room(_request: Request, error: RoomExpired) -> JSONResponse:
    return _envelope(410, "room_expired", str(error))


@app.exception_handler(RoomIncompatible)
async def incompatible_room(_request: Request, error: RoomIncompatible) -> JSONResponse:
    return _envelope(409, "room_incompatible", str(error))


@lru_cache
def store() -> Store:
    s = Store(DSN)
    try:
        s.init()
    except Exception:
        s.close()
        raise
    return s


class NewRoom(BaseModel):
    scenario: str = "case1"
    pm_name: str = Field("", max_length=40)
    mp_name: str = Field("", max_length=40)
    solo_role: str | None = Field(None, pattern="^(pm|mp)$")  # play alone; the bot takes the other seat
    variant: str | None = Field(None, max_length=80)  # test-only; see pinned_variant


def seat(room_id: str, authorization: str = Header("")) -> str:
    token = authorization.removeprefix("Bearer ").strip()
    try:
        return store().auth(room_id, token)
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e


@app.get("/metrics", include_in_schema=False)
def metrics(authorization: str = Header("")) -> Response:
    """Prometheus scrape target. Operational counts only. Behind Caddy it is never routed publicly; on a host
    with no private network (Render) set FUNDFORGE_METRICS_TOKEN and scrape with that bearer token."""
    token = os.environ.get("FUNDFORGE_METRICS_TOKEN", "")
    if token and not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(404, "not found")
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/api/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@app.get("/api/ready")
def ready() -> dict[str, bool]:
    """Readiness: the schema is migrated and the database answers. Deploy healthchecks gate on this."""
    try:
        with store().pool.connection(timeout=5) as c:
            c.execute("select 1 from schema_migrations limit 1")
    except Exception as e:
        raise HTTPException(503, "database not ready") from e
    return {"ok": True}


def pinned_variant(scenario: str, requested: str | None, enabled: bool) -> str | None:
    """The variant a new room must use, or None to draw a hidden one as usual.

    ``requested`` is the client's choice and ``enabled`` is FUNDFORGE_TEST_VARIANTS. A listed scenario's
    variants are ``scenario_variants(scenario)``; generated rooms (``GENERATED``) take ``seed:<text>``.
    Refuse with ``ApiError(status, code, message)``.
    """
    if requested is None:
        return None
    if not enabled:  # refuse loudly so a misconfigured test run cannot silently draw a random market
        raise ApiError(403, "variant_forbidden", "choosing the market variant is disabled on this server")
    if scenario == GENERATED:
        known = requested.startswith("seed:") and len(requested) > 5
    else:  # an unknown scenario is refused by the store with its own message
        known = scenario not in SCENARIOS or requested in scenario_variants(scenario)
    if not known:
        raise ApiError(422, "invalid_request", f"unknown variant {requested!r} for scenario {scenario!r}")
    return requested


@app.post("/api/rooms", status_code=201, response_model=NewRoomResponse)
def create_room(body: NewRoom, request: Request, x_session: str = Header("")) -> dict[str, Any]:
    if not room_creations.allow(client_ip(request)):
        raise ApiError(429, "rate_limited", f"at most {room_creations.per_window} new rooms per hour from one address")
    variant = pinned_variant(body.scenario, body.variant, TEST_VARIANTS)
    try:
        room = store().create_room(body.scenario, body.pm_name, body.mp_name, variant, solo_role=body.solo_role)
    except CommandRejected as e:
        raise HTTPException(422, str(e)) from e
    # a signed-in creator takes their solo seat, or the PM seat of a hosted room
    arena.link_seat(store(), room["room_id"], body.solo_role or "pm", arena.account(store(), x_session))
    return room


@app.post("/api/rooms/{room_id}/invite", response_model=InviteResponse)
def invite(room_id: str, authorization: str = Header("")) -> dict[str, str]:
    """A seated partner asks for a short join code for the other seat."""
    try:
        return store().invite(room_id, authorization.removeprefix("Bearer ").strip())
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e
    except CommandRejected as e:
        raise HTTPException(422, str(e)) from e


class JoinRequest(BaseModel):
    code: str = Field(min_length=1, max_length=16)


@app.post("/api/join", response_model=JoinResponse)
def join(body: JoinRequest, request: Request, x_session: str = Header("")) -> dict[str, str]:
    if not join_attempts.allow(client_ip(request)):
        raise ApiError(429, "rate_limited", f"at most {join_attempts.per_window} join attempts per hour per address")
    try:
        seat_ = store().join(body.code)
    except PermissionError as e:
        raise ApiError(404, "not_found", str(e)) from e
    arena.link_seat(store(), seat_["room_id"], seat_["role"], arena.account(store(), x_session))
    return seat_


# ---------- Arena accounts (email magic link), verified results and leaderboard ----------

def account(x_session: str = Header("")) -> str:
    user = arena.account(store(), x_session)
    if user is None:
        raise ApiError(401, "unauthorized", "sign in first")
    return user


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class TokenBody(BaseModel):
    token: str = Field(min_length=10, max_length=100)


class Rename(BaseModel):
    display_name: str = Field(min_length=2, max_length=24)


@app.post("/api/auth/request", status_code=202)
def auth_request(body: LoginRequest, request: Request) -> dict[str, bool]:
    """Email a sign-in link. The answer is the same for known and unknown addresses."""
    if not login_requests.allow(client_ip(request)):
        raise ApiError(429, "rate_limited", f"at most {login_requests.per_window} sign-in emails per hour per address")
    try:
        arena.request_login(store(), body.email)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return {"ok": True}


@app.post("/api/auth/verify", response_model=SessionResponse)
def auth_verify(body: TokenBody) -> dict[str, str]:
    try:
        return arena.verify_login(store(), body.token)
    except arena.AuthError as e:
        raise HTTPException(401, str(e)) from e


@app.post("/api/auth/signout", status_code=204)
def auth_signout(x_session: str = Header("")) -> Response:
    arena.sign_out(store(), x_session)
    return Response(status_code=204)


@app.get("/api/me", response_model=Profile)
def me(user: str = Depends(account)) -> dict[str, Any]:
    return arena.profile(store(), user)


@app.patch("/api/me", response_model=Profile)
def rename_me(body: Rename, user: str = Depends(account)) -> dict[str, Any]:
    try:
        arena.rename(store(), user, body.display_name)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return arena.profile(store(), user)


@app.post("/api/rooms/{room_id}/result", response_model=ResultDetail)
def submit_result(room_id: str, user: str = Depends(seat)) -> dict[str, Any]:
    """Rank a finished room. The server replays and verifies it; the client sends no score."""
    try:
        return arena.record_result(store(), room_id)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    except (ReplayDivergence, RoomIncompatible) as e:
        raise ApiError(409, "conflict", f"the room did not verify, so it is not ranked: {e}") from e


@app.get("/api/leaderboard", response_model=list[LeaderRow])
def leaderboard(scenario: str = Query("case1", max_length=40),
                limit: int = Query(20, ge=1, le=100)) -> list[dict[str, Any]]:
    return arena.leaderboard(store(), scenario, limit)


@app.get("/api/results/{room_id}", response_model=ResultDetail)
def public_result(room_id: str) -> dict[str, Any]:
    """A recorded result and its public command timeline (chat excluded); anyone may read it."""
    try:
        return arena.result(store(), room_id)
    except KeyError as e:
        raise HTTPException(404, "no recorded result for this room") from e


@app.post("/api/results/{room_id}/verify", response_model=Reverify)
def public_reverify(room_id: str, request: Request) -> dict[str, Any]:
    """Replay a ranked room again from its command log and compare with the recorded digest."""
    if not public_verifies.allow(client_ip(request)):
        raise ApiError(429, "rate_limited", f"at most {public_verifies.per_window} verifications per hour")
    try:
        recorded = arena.result(store(), room_id)["journal_digest"]
    except KeyError as e:
        raise HTTPException(404, "no recorded result for this room") from e
    try:
        digest = store().verify(room_id)["journal_digest"]
    except (ReplayDivergence, RoomIncompatible) as e:
        return {"ok": False, "journal_digest": None, "matches_recorded": False, "error": str(e)}
    return {"ok": True, "journal_digest": digest, "matches_recorded": digest == recorded, "error": None}


# A room can only become incompatible (new rules/tape) when the deployed code or data changes; the epoch hashes
# them, so the first poll after such a deploy takes the full path, which checks compatibility. It must be the same
# in every worker process: a random per-process token made each of N workers reject the others' ETags (B3 at
# 4 workers: 30% 304s instead of 93%).
def _code_epoch() -> str:
    h = hashlib.sha256()
    root = Path(__file__).parent
    for f in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes())
    return h.hexdigest()[:8]


EPOCH = _code_epoch()


def _etag(version: int, running: bool) -> str:
    # Everything in a view is fixed by the room version and clock state; ``next_tick_in`` is measured
    # from when the client received the full view, so a 304 keeps that view and its arrival time.
    return f'"{EPOCH}-v{version}-{int(running)}"'


@app.get("/api/rooms/{room_id}/view", response_model=None,
         responses={200: {"model": RoomView}, 304: {"description": "Unchanged since If-None-Match"}})
def view(room_id: str, authorization: str = Header(""),
         if_none_match: str | None = Header(None)) -> dict[str, Any] | Response:
    headers = {"Cache-Control": "private, no-cache"}
    try:  # seat check and clock in one query: most polls end at the 304 below
        user, info = store().seat_clock(room_id, authorization.removeprefix("Bearer ").strip())
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e
    if if_none_match is not None and if_none_match == _etag(info["version"], info["running"]):
        return Response(status_code=304, headers={**headers, "ETag": if_none_match})
    version, s, names = store().session(room_id)
    info = store().clock_info(room_id)
    realtime = {k: v for k, v in info.items() if k != "version"}
    body = {"names": names, **s.view(user), "version": version, "realtime": realtime}
    return JSONResponse(body, headers={**headers, "ETag": _etag(version, info["running"])})


@app.get("/api/rooms/{room_id}/ledger", response_model=LedgerPage)
def ledger(room_id: str, entity: str = "fund", after: int | None = Query(None, ge=0),
           user: str = Depends(seat)) -> dict[str, Any]:
    """The newest 1,000 entries, or with ``after`` the entries following that many (the previous ``next``)."""
    if entity not in ("fund", "firm"):
        raise HTTPException(422, "entity must be fund or firm")
    _, s, _ = store().session(room_id)
    entries = [x.canonical() for x in s.e.j.entries if x.entity == entity]
    page = entries[-1000:] if after is None else entries[after:after + 1000]
    start = len(entries) - len(page) if after is None else min(after, len(entries))
    return {"entity": entity, "entries": page, "next": start + len(page), "digest": s.e.j.digest()}


@app.get("/api/rooms/{room_id}/terminal", response_model=TerminalView, response_model_exclude_unset=True)
def terminal(room_id: str, user: str = Depends(seat)) -> dict[str, Any]:
    """Authenticated read-only analytics at one consistent room version."""
    try:
        version, s, _ = store().session(room_id)
    except RoomIncompatible as e:
        raise HTTPException(409, str(e)) from e
    role = s.role_of(user)
    return {**snapshot(s.e, role), "version": version}


class DebriefRequest(BaseModel):
    version: int = Field(ge=0)
    omit_seq: int | None = Field(None, ge=1)


@app.post("/api/rooms/{room_id}/debrief", response_model=Debrief, response_model_exclude_unset=True)
def debrief(room_id: str, body: DebriefRequest, user: str = Depends(seat)) -> dict[str, Any]:
    try:
        version, s, _ = store().session(room_id)
        s.role_of(user)
        if body.version != version:
            raise HTTPException(409, "room changed; refresh before replaying")
        return replay(s, body.omit_seq)
    except RoomIncompatible as e:
        raise HTTPException(409, str(e)) from e
    except CommandRejected as e:
        raise HTTPException(422, str(e)) from e


class LiquidityRequest(BaseModel):
    version: int = Field(ge=0)
    long_shock: str = Field("-0.15", pattern=r"^-?\d{1,2}(\.\d{1,6})?$", max_length=12)
    short_shock: str = Field("0.10", pattern=r"^-?\d{1,2}(\.\d{1,6})?$", max_length=12)
    volume_scale: str = Field("1", pattern=r"^\d(\.\d{1,6})?$", max_length=9)
    horizon: int = Field(5, ge=1, le=10)


@app.post("/api/rooms/{room_id}/liquidity")
def liquidity(room_id: str, body: LiquidityRequest, user: str = Depends(seat)) -> dict[str, Any]:
    try:
        version, s, _ = store().session(room_id)
        s.role_of(user)
        if body.version != version:
            raise HTTPException(409, "room changed; refresh before running the liquidity lab")
        return {"version": version, "as_of": {"day": s.e.ev.day, "phase": s.e.ev.phase},
                "comparisons": [project(s.e, body.long_shock, body.short_shock, body.horizon,
                                        body.volume_scale, strategy) for strategy in STRATEGIES]}
    except RoomIncompatible as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@app.post("/api/rooms/{room_id}/commands")
def command(room_id: str, body: CommandBody, user: str = Depends(seat),
            idempotency_key: str = Header(..., max_length=100)) -> dict[str, Any]:
    # The validated shape, not the raw body, is what the log stores: whole floats become ints, so a Godot
    # client's 1250.0 and a web client's 1250 are the same command (and the same idempotency fingerprint).
    cmd = body.root.model_dump(mode="json", exclude_unset=True)
    try:
        result = store().apply(room_id, user, idempotency_key, cmd)
    except RoomIncompatible as e:
        raise ApiError(409, "room_incompatible", str(e)) from e
    except KeyReused as e:
        raise ApiError(409, "key_reused", str(e)) from e
    except CommandRejected as e:
        raise ApiError(422, "rejected", str(e) or "command rejected") from e
    except (KeyError, TypeError, ValueError) as e:
        raise ApiError(422, "invalid_command", str(e) or "invalid command") from e
    if room_id in hub.rooms or hub.publish:  # tell live clients (here or on other workers) to poll now
        hub.nudge_threadsafe(room_id, store().clock_info(room_id)["version"])
    return result


@app.websocket("/api/rooms/{room_id}/presence")
async def presence(ws: WebSocket, room_id: str) -> None:
    """Ephemeral partner positions and version nudges; see fundforge.presence. Never touches the journal."""
    await ws.accept()
    try:
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), presence_rules.HELLO_SECONDS))
        token = hello.get("token") if isinstance(hello, dict) and hello.get("type") == "hello" else None
        if not isinstance(token, str):
            raise PermissionError("send {type: hello, token} first")
        role = await asyncio.to_thread(store().seat_role, room_id, token)
        version = (await asyncio.to_thread(store().clock_info, room_id))["version"]
        conn = hub.join(room_id, role)
    except (TimeoutError, PermissionError, json.JSONDecodeError, KeyError) as e:
        await ws.close(presence_rules.UNAUTHORIZED, str(e)[:100] or "unauthorized")
        return
    except presence_rules.PresenceError as e:
        await ws.close(presence_rules.TOO_MANY, str(e))
        return
    except WebSocketDisconnect:
        return
    conn.send({"type": "welcome", "role": role, "version": version, "partners": hub.partners(conn)})

    async def pump() -> None:
        while True:
            await ws.send_json(await conn.queue.get())

    sender = asyncio.create_task(pump())
    try:
        while True:
            text = await ws.receive_text()
            try:
                pos = presence_rules.parse_move(text)
            except presence_rules.PresenceError as e:
                conn.send({"type": "error", "message": str(e)})
                continue
            if conn.bucket.take():
                hub.move(conn, pos)
            else:
                conn.dropped += 1
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sender
        hub.leave(conn)


@app.get("/api/rooms/{room_id}/verify")
def verify(room_id: str, user: str = Depends(seat)) -> dict[str, Any]:
    """Re-derive the whole room from tape + command log and compare with every stored row."""
    try:
        return {"ok": True, **store().verify(room_id)}
    except (ReplayDivergence, RoomIncompatible) as e:
        return {"ok": False, "error": str(e)}
