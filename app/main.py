"""Application factory: lifespan wiring and FastAPI app creation."""

import html
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from app.api.routes import admin, chat, documents, health, products, sessions, tickets
from app.config.settings import Settings, get_settings
from app.core.error_codes import ErrorCode
from app.core.exceptions import AppError
from app.core.ids import new_request_id, new_trace_id
from app.observability.context import bind_request_context, reset_request_context
from app.observability.logging import configure_logging
from app.schemas.common import APIErrorBody
from app.services.container import build_container

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Build the container on startup and release it on shutdown."""
    settings = get_settings()
    configure_logging(settings)
    container = await build_container(settings, seed=settings.seed_demo_data)
    app.state.container = container
    try:
        yield
    finally:
        await container.aclose()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the FastAPI application.

    Registers the routers under ``api_v1_prefix``, installs request-scoped
    context, and maps application errors to the stable JSON error envelope.

    Args:
        settings: Optional settings override; when omitted the cached settings
            are used. Passing an explicit value clears the settings cache first,
            which is what tests rely on.

    Returns:
        A fully wired FastAPI application with the container bound in ``lifespan``.
    """
    if settings is not None:
        from app.config.settings import clear_settings_cache

        clear_settings_cache()
    resolved = settings or get_settings()
    app = FastAPI(
        title="Adaptive-RAG Customer Service",
        version="0.1.0",
        lifespan=lifespan,
    )
    prefix = resolved.api_v1_prefix

    @app.get("/products/{sku}.svg", include_in_schema=False)
    async def product_image(sku: str) -> Response:
        """Local vector illustration for a catalog SKU, with a generic fallback."""
        image = Path(__file__).parent / "web" / "products" / f"{sku}.svg"
        if image.is_file():
            return FileResponse(image, media_type="image/svg+xml")
        label = html.escape(sku.replace("SKU-", "")[:14])
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">'
            '<rect width="120" height="120" rx="18" fill="#edf4f1"/>'
            '<circle cx="60" cy="52" r="28" fill="#8fb3a7"/>'
            '<rect x="34" y="82" width="52" height="8" rx="4" fill="#2f6b5e"/>'
            f'<text x="60" y="108" text-anchor="middle" font-size="11" fill="#2b332f" '
            f'font-family="sans-serif">{label}</text></svg>'
        )
        return Response(svg, media_type="image/svg+xml")

    app.include_router(health.router, prefix=prefix)
    app.include_router(chat.router, prefix=prefix)
    app.include_router(sessions.router, prefix=prefix)
    app.include_router(documents.router, prefix=prefix)
    app.include_router(admin.router, prefix=prefix)
    app.include_router(products.router, prefix=prefix)
    app.include_router(products.page_router)
    app.include_router(tickets.router, prefix=prefix)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        trace_id = request.headers.get("x-trace-id") or new_trace_id()
        request_id = request.headers.get("x-request-id") or new_request_id()
        tokens = bind_request_context(trace_id=trace_id, request_id=request_id)
        request.state.trace_id = trace_id
        request.state.request_id = request_id
        try:
            response = await call_next(request)
            response.headers["x-trace-id"] = trace_id
            response.headers["x-request-id"] = request_id
            return response
        finally:
            reset_request_context(tokens)

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        body = APIErrorBody(
            error_code=exc.error_code,
            message=exc.message,
            trace_id=getattr(request.state, "trace_id", "-"),
        )
        return JSONResponse(status_code=exc.http_status, content=body.model_dump(mode="json"))

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = exc.errors() if resolved.app_env != "production" else None
        body = APIErrorBody(
            error_code=ErrorCode.INVALID_REQUEST,
            message="invalid request",
            trace_id=getattr(request.state, "trace_id", "-"),
            details={"errors": details} if details else None,
        )
        return JSONResponse(status_code=422, content=body.model_dump(mode="json"))

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, StarletteHTTPException):
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        logger.exception(
            "unhandled_error", extra={"trace_id": getattr(request.state, "trace_id", "-")}
        )
        body = APIErrorBody(
            error_code=ErrorCode.INTERNAL_ERROR,
            message="internal error",
            trace_id=getattr(request.state, "trace_id", "-"),
        )
        return JSONResponse(status_code=500, content=body.model_dump(mode="json"))

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        """Desktop-style chat UI served at the root path."""
        page = Path(__file__).parent / "web" / "index.html"
        return FileResponse(
            page,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store, max-age=0"},
        )

    @app.get("/admin-console", include_in_schema=False)
    async def admin_console() -> FileResponse:
        """Business console for users, orders, refunds and products."""
        page = Path(__file__).parent / "web" / "admin.html"
        return FileResponse(
            page,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store, max-age=0"},
        )

    @app.get("/favicon.png", include_in_schema=False)
    async def favicon() -> FileResponse:
        """App icon used by the browser tab and the desktop app window."""
        icon = Path(__file__).parent / "web" / "favicon.png"
        return FileResponse(
            icon, media_type="image/png", headers={"Cache-Control": "no-store, max-age=0"}
        )

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon_ico() -> FileResponse:
        """Windows / browser tab icon."""
        icon = Path(__file__).parent / "web" / "favicon.ico"
        return FileResponse(
            icon, media_type="image/x-icon", headers={"Cache-Control": "no-store, max-age=0"}
        )

    return app
