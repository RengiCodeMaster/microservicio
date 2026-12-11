import math
import threading
import time
import uuid
from collections import defaultdict, deque

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from src.core.config import settings
from src.core.logging import logger
from src.schemas.problem_details import ProblemDetails

RATE_LIMIT_EXEMPT_PATHS: set[str] = {"/health/live", "/health/ready"}


class SlidingWindowRateLimiter:
    """Limitador de tasa en memoria por ventana deslizante de 60 segundos."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check_and_record(
        self,
        key: str,
        limit: int,
        window_sec: float = 60.0,
    ) -> tuple[bool, int]:
        if limit <= 0:
            return False, int(window_sec)

        now = time.monotonic()
        cutoff = now - window_sec

        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= limit:
                retry_after = max(1, math.ceil(window_sec - (now - bucket[0])))
                return False, retry_after

            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()


def _extract_client_ip(request: Request) -> str:
    if settings.TRUSTED_PROXY_HEADERS:
        forwarded_for = request.headers.get("X-Forwarded-For")
        if forwarded_for:
            return forwarded_for.split(",")[0].strip() or "unknown"
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Inyecta cabeceras HTTP de endurecimiento en todas las respuestas (SPEC-11)."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), microphone=(), camera=()",
        )

        is_https = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
        if settings.ENV.lower() == "production" or is_https:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Mitiga ráfagas devolviendo 429 RFC 9457 sin afectar probes de salud (SPEC-11 / SEC-003)."""

    def __init__(self, app, limiter: SlidingWindowRateLimiter = rate_limiter) -> None:
        super().__init__(app)
        self.limiter = limiter

    async def dispatch(self, request: Request, call_next):
        if not settings.RATE_LIMIT_ENABLED or request.url.path in RATE_LIMIT_EXEMPT_PATHS:
            return await call_next(request)

        client_ip = _extract_client_ip(request)
        limit = settings.RATE_LIMIT_REQUESTS_PER_MIN
        allowed, retry_after = self.limiter.check_and_record(client_ip, limit=limit)

        if not allowed:
            correlation_id = (
                getattr(request.state, "correlation_id", None)
                or request.headers.get("X-Correlation-ID")
                or str(uuid.uuid4())
            )
            logger.warning(
                f"Rate limit excedido para {request.method} {request.url.path}",
                extra={"correlation_id": correlation_id},
            )
            problem = ProblemDetails(
                type="https://banco.com/errors/ERR_RATE_LIMIT_EXCEEDED",
                title="Límite de Peticiones Excedido",
                status=429,
                detail=f"Se superó el límite permitido de {limit} peticiones por minuto.",
                instance=str(request.url.path),
                code="ERR_RATE_LIMIT_EXCEEDED",
                correlation_id=correlation_id,
            )
            return JSONResponse(
                status_code=429,
                content=problem.model_dump(mode="json"),
                media_type="application/problem+json",
                headers={
                    "Retry-After": str(retry_after),
                    "X-Correlation-ID": correlation_id,
                },
            )

        return await call_next(request)
