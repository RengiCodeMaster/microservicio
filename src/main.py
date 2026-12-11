import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from src.api.health import router as health_router
from src.api.v1.deposits import router as deposits_router
from src.core.config import settings
from src.core.database import Base, engine
from src.core.exceptions import AppException
from src.core.logging import logger, shutdown_logging
from src.core.security import RateLimitMiddleware, SecurityHeadersMiddleware
from src.domain.models import ChannelType
from src.schemas.problem_details import ProblemDetails


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Inicialización de tablas en la base de datos
    logger.info("Inicializando esquema de base de datos...")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("Microservicio de Depósitos USD iniciado correctamente.")
    yield
    logger.info("Cerrando conexiones de base de datos...")
    await engine.dispose()
    shutdown_logging()


def create_app() -> FastAPI:
    docs_active = settings.docs_active
    cors_origins = settings.cors_origins_list

    application = FastAPI(
        title="USD Deposit Microservice",
        version="1.0.0",
        description="Microservicio bancario para la gestión, validación y acreditación de depósitos en dólares americanos (USD).",
        lifespan=lifespan,
        docs_url="/docs" if docs_active else None,
        redoc_url="/redoc" if docs_active else None,
        openapi_url="/openapi.json" if docs_active else None,
    )

    # Orden de middlewares: el último registrado es el más externo
    application.add_middleware(RateLimitMiddleware)

    @application.middleware("http")
    async def correlation_and_metrics_middleware(request: Request, call_next):
        correlation_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
        request.state.correlation_id = correlation_id
        start_time = time.perf_counter()

        response = await call_next(request)

        elapsed_ms = (time.perf_counter() - start_time) * 1000.0
        response.headers["X-Correlation-ID"] = correlation_id

        log_extra = {
            "correlation_id": correlation_id,
            "duration_ms": round(elapsed_ms, 2),
        }
        raw_channel = request.headers.get("X-Channel")
        if raw_channel in {c.value for c in ChannelType}:
            log_extra["channel"] = raw_channel

        logger.info(
            f"{request.method} {request.url.path} -> {response.status_code} ({elapsed_ms:.2f}ms)",
            extra=log_extra,
        )
        return response

    application.add_middleware(SecurityHeadersMiddleware)

    if cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "X-Correlation-ID",
                "traceparent",
                "Idempotency-Key",
                "X-Idempotency-Key",
                "X-Channel",
            ],
            expose_headers=["X-Correlation-ID", "Retry-After"],
        )

    # Manejador de Excepciones Financieras (RFC 7807 / 9457)
    @application.exception_handler(AppException)
    async def handle_app_exception(request: Request, exc: AppException):
        correlation_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
        problem = ProblemDetails(
            type=f"https://banco.com/errors/{exc.code}",
            title=exc.title,
            status=exc.status_code,
            detail=exc.detail,
            instance=str(request.url.path),
            code=exc.code,
            correlation_id=correlation_id,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=problem.model_dump(mode="json"),
            headers={"Content-Type": "application/problem+json", "X-Correlation-ID": correlation_id},
        )

    # Manejador de Errores de Validación Pydantic (RFC 7807 / 9457)
    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError):
        correlation_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
        errors_str = "; ".join([f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in exc.errors()])
        problem = ProblemDetails(
            type="https://banco.com/errors/VALIDATION_ERROR",
            title="Error de validación en la solicitud",
            status=422,
            detail=errors_str,
            instance=str(request.url.path),
            code="ERR_PAYLOAD_VALIDATION",
            correlation_id=correlation_id,
        )
        return JSONResponse(
            status_code=422,
            content=problem.model_dump(mode="json"),
            headers={"Content-Type": "application/problem+json", "X-Correlation-ID": correlation_id},
        )

    # Manejador global de errores internos sin fuga de información (SPEC-11)
    @application.exception_handler(Exception)
    async def handle_unexpected_exception(request: Request, exc: Exception):
        correlation_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
        logger.error(
            f"Error interno no controlado en {request.method} {request.url.path}",
            extra={"correlation_id": correlation_id},
            exc_info=True,
        )
        problem = ProblemDetails(
            type="https://banco.com/errors/ERR_INTERNAL_SERVER",
            title="Error interno del servidor",
            status=500,
            detail="Ocurrió un error inesperado procesando la solicitud.",
            instance=str(request.url.path),
            code="ERR_INTERNAL_SERVER",
            correlation_id=correlation_id,
        )
        return JSONResponse(
            status_code=500,
            content=problem.model_dump(mode="json"),
            headers={"Content-Type": "application/problem+json", "X-Correlation-ID": correlation_id},
        )

    # Registrar Routers
    application.include_router(health_router)
    application.include_router(deposits_router)

    return application


app = create_app()


if __name__ == "__main__":
    import os

    import uvicorn
    uvicorn.run(
        "src.main:app",
        host=os.getenv("UVICORN_HOST", "127.0.0.1"),
        port=settings.PORT,
        reload=True,
        server_header=False,
    )
