"""Rate limiting middleware for expensive raster tile rendering."""

from __future__ import annotations

import logging
import math
import os

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from shared.database import get_session
from shared.identity import credential_id_from_token
from shared.identity_capabilities import capability_id_from_token
from shared.organization_saas import RequestQuotaDecision, consume_request_quota
from shared.platform_identity import platform_credential_id_from_token

from . import security

logger = logging.getLogger("droneai.rate_limit")

BODY_CREDENTIAL_PATHS = {
    ("POST", "/auth/session"),
    ("POST", "/auth/capabilities/redeem"),
}
PUBLIC_IDENTITY_EXEMPT_PATHS = {"/", "/live", "/ready"}


class HttpAsgiMiddleware:
    """Pure ASGI base that passes non-HTTP scopes straight through."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        await self.handle_http(Request(scope, receive=receive), scope, receive, send)

    async def handle_http(
        self,
        request: Request,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        await self.app(scope, receive, send)


def _send_with_default_headers(
    send: Send,
    extra_headers: dict[str, str],
) -> Send:
    async def send_wrapper(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = MutableHeaders(scope=message)
            for name, value in extra_headers.items():
                headers.setdefault(name, value)
        await send(message)

    return send_wrapper


def _unverified_request_token(request: Request) -> str | None:
    api_key = request.headers.get("x-api-key")
    if api_key:
        return str(api_key).strip()
    authorization = str(request.headers.get("authorization", ""))
    scheme, _, bearer = authorization.partition(" ")
    if scheme.lower() == "bearer" and bearer.strip():
        return bearer.strip()
    cookie = request.cookies.get(security.SESSION_COOKIE_NAME)
    return str(cookie).strip() if cookie else None


def _raw_public_credential_identity(token: str | None) -> str | None:
    if not token:
        return None
    for realm, parser in (
        ("tenant", credential_id_from_token),
        ("platform", platform_credential_id_from_token),
        ("capability", capability_id_from_token),
    ):
        public_id = parser(token)
        if public_id is not None:
            return f"{realm}:{public_id}"
    return None


def _public_credential_identity(token: str | None) -> str | None:
    if not token:
        return None
    return _raw_public_credential_identity(token) or security._session_public_credential_identity(token)


def consume_identity_rate_limit(
    request: Request,
    token: str | None = None,
    *,
    session_bucket: bool = False,
) -> tuple[float | None, int]:
    """Consume peer-wide and public-credential or session buckets without a DB lookup."""

    peer = request.client.host if request.client else "unknown"
    retry_after = security.identity_peer_rate_limiter.consume(f"identity:peer:{peer}")
    if retry_after is not None:
        return (
            retry_after,
            security.identity_peer_rate_limiter.requests_per_minute,
        )
    raw_token = token if token is not None else _unverified_request_token(request)
    raw_identity = _raw_public_credential_identity(raw_token)
    if raw_identity is not None:
        retry_after = security.identity_credential_rate_limiter.consume(
            f"identity:credential:{raw_identity}"
        )
        return (
            retry_after,
            security.identity_credential_rate_limiter.requests_per_minute,
        )
    session_identity = (
        security._session_public_credential_identity(raw_token)
        if raw_token
        else None
    )
    if session_identity is None:
        return None, security.identity_peer_rate_limiter.requests_per_minute
    if session_bucket:
        retry_after = security.identity_session_rate_limiter.consume(
            f"identity:session:{session_identity}"
        )
        return (
            retry_after,
            security.identity_session_rate_limiter.requests_per_minute,
        )
    retry_after = security.identity_credential_rate_limiter.consume(
        f"identity:credential:{session_identity}"
    )
    return (
        retry_after,
        security.identity_credential_rate_limiter.requests_per_minute,
    )


def enforce_identity_rate_limit(
    request: Request,
    token: str | None = None,
    *,
    session_bucket: bool = False,
) -> None:
    """Fail closed before an identity credential causes database work."""

    try:
        retry_after, limit = consume_identity_rate_limit(
            request,
            token,
            session_bucket=session_bucket,
        )
    except Exception as error:
        logger.exception("Identity rate limiter unavailable")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Identity rate limiter unavailable",
        ) from error
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Identity request rate limit exceeded",
            headers={
                "Retry-After": str(max(1, math.ceil(retry_after))),
                "X-RateLimit-Scope": "identity",
                "X-RateLimit-Limit": str(limit),
            },
        )


class IdentityRateLimitMiddleware(HttpAsgiMiddleware):
    """Protect every token-bearing request before authentication reaches DB."""

    async def handle_http(
        self,
        request: Request,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        token = _unverified_request_token(request)
        identity_path = request.url.path.startswith(("/auth", "/platform"))
        skip = (request.method, request.url.path) in BODY_CREDENTIAL_PATHS or (
            request.method == "DELETE" and request.url.path == "/auth/session"
        )
        exempt_public = request.method == "OPTIONS" or request.url.path in PUBLIC_IDENTITY_EXEMPT_PATHS
        if skip or exempt_public or (not identity_path and token is None):
            await self.app(scope, receive, send)
            return
        try:
            await run_in_threadpool(
                lambda: enforce_identity_rate_limit(
                    request,
                    token,
                    session_bucket=not identity_path,
                )
            )
        except HTTPException as error:
            await JSONResponse(
                status_code=error.status_code,
                content={"detail": error.detail},
                headers=error.headers,
            )(scope, receive, send)
            return
        await self.app(scope, receive, send)


def organization_request_quotas_enabled() -> bool:
    raw = (
        os.getenv(
            "DRONEAI_ORGANIZATION_REQUEST_QUOTAS_ENABLED",
            "false",
        )
        .strip()
        .lower()
    )
    if raw not in {"true", "false"}:
        raise RuntimeError("DRONEAI_ORGANIZATION_REQUEST_QUOTAS_ENABLED must be true or false")
    return raw == "true"


def rate_limit_identity(request: Request) -> str:
    """Prefer the authenticated subject over ingress-dependent source addresses."""
    principal = security.authenticate_request(request)
    if principal is not None:
        return f"organization:{principal.organization_id}:subject:{principal.subject}"
    peer = request.client.host if request.client else "unknown"
    return f"peer:{peer}"


class RasterTileRateLimitMiddleware(HttpAsgiMiddleware):
    async def handle_http(
        self,
        request: Request,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        is_tile_request = (
            request.method == "GET"
            and request.url.path.startswith("/maps/")
            and "/tiles/" in request.url.path
            and request.url.path.endswith(".png")
        )
        if not is_tile_request:
            await self.app(scope, receive, send)
            return

        identity = await run_in_threadpool(rate_limit_identity, request)
        retry_after = await run_in_threadpool(
            security.tile_rate_limiter.consume,
            identity,
        )
        if retry_after is not None:
            await JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "Raster tile rate limit exceeded"},
                headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
            )(scope, receive, send)
            return
        wrapped_send = _send_with_default_headers(
            send,
            {"X-RateLimit-Limit": str(security.tile_rate_limiter.requests_per_minute)},
        )
        await self.app(scope, receive, wrapped_send)


class OrganizationRequestQuotaMiddleware(HttpAsgiMiddleware):
    """Enforce an optional commercial request budget across API replicas."""

    async def handle_http(
        self,
        request: Request,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if not organization_request_quotas_enabled():
            await self.app(scope, receive, send)
            return
        if request.method == "OPTIONS" or request.url.path in {
            "/",
            "/live",
            "/ready",
        }:
            await self.app(scope, receive, send)
            return
        principal = await run_in_threadpool(security.authenticate_request, request)
        if principal is None or principal.realm != "tenant":
            await self.app(scope, receive, send)
            return
        try:
            decision = await run_in_threadpool(
                lambda: _consume_organization_request(
                    principal.organization_id,
                    principal.subject,
                )
            )
        except Exception:
            logger.exception(
                "Organization request quota failed for %s",
                principal.organization_id,
            )
            await JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"detail": "Organization request quota unavailable"},
            )(scope, receive, send)
            return
        if decision.retry_after_seconds is not None:
            await JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "Organization request quota exceeded"},
                headers={
                    "Retry-After": str(max(1, math.ceil(decision.retry_after_seconds))),
                    "X-RateLimit-Scope": "organization",
                    "X-RateLimit-Limit": str(decision.requests_per_minute),
                },
            )(scope, receive, send)
            return
        if decision.requests_per_minute is not None:
            send = _send_with_default_headers(
                send,
                {
                    "X-RateLimit-Scope": "organization",
                    "X-RateLimit-Limit": str(decision.requests_per_minute),
                },
            )
        await self.app(scope, receive, send)


def _consume_organization_request(
    organization_id: str,
    actor_subject: str,
) -> RequestQuotaDecision:
    with get_session(organization_id=organization_id) as session:
        return consume_request_quota(
            session,
            organization_id=organization_id,
            actor_subject=actor_subject,
        )
