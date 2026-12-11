"""Punto de entrada: arma los módulos y publica la API y la pantalla."""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.routes import build_router, register_errors
from app.checkout.guard import CheckoutGuard
from app.config import Settings
from app.domain.ports import LLMClient, RappiGateway
from app.llm.claude import ClaudeLLM
from app.matching.matcher import Matcher
from app.observability.tracer import JsonlTracer, traced_calls
from app.orchestrator.flow import Flow
from app.rappi.gateway import McpRappiGateway
from app.rappi.session import RappiSession
from app.recipes.interpreter import RecipeInterpreter

WEB_DIR = Path(__file__).parent / "web"
MAX_BODY_BYTES = 8_000_000  # una foto de 5 MB en base64 y algo de margen
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    # La pantalla y los datos de la sesión nunca se sirven desde la caché.
    "Cache-Control": "no-store",
}


def create_app(
    settings: Settings | None = None,
    *,
    gateway: RappiGateway | None = None,
    recipe_llm: LLMClient | None = None,
    matching_llm: LLMClient | None = None,
    tracer: JsonlTracer | None = None,
) -> FastAPI:
    """Las dependencias se pueden inyectar para probar sin red ni tokens."""
    settings = settings or Settings()
    tracer = tracer or JsonlTracer()
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # no registrar cada URL

    # ── Rappi ───────────────────────────────────────────────────────────────
    session = None
    if gateway is None:
        session = RappiSession()
        gateway = McpRappiGateway(traced_calls(session.call_tool, tracer))

    # ── Modelos: uno para la receta y otro para validar ─────────────────────
    key = settings.anthropic_api_key.get_secret_value()
    recipe_llm = recipe_llm or ClaudeLLM(key, settings.model_recipe, tracer)
    matching_llm = matching_llm or ClaudeLLM(key, settings.model_matching, tracer)

    # ── Una sola sesión: la versión 1 es de un único usuario ────────────────
    flow = Flow(
        gateway,
        RecipeInterpreter(recipe_llm),
        Matcher(matching_llm),
        CheckoutGuard(gateway, settings.demo_mode),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        if session:
            await session.aclose()

    app = FastAPI(title="De receta a mercado", lifespan=lifespan, docs_url=None, redoc_url=None)

    # ── Protecciones para un servicio local ─────────────────────────────────
    # Solo se atiende a "localhost" (evita DNS rebinding) y las peticiones que
    # cambian algo deben traer una cabecera que otro sitio web no puede enviar.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def protect(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        changes = request.method not in ("GET", "HEAD", "OPTIONS")
        if changes and request.headers.get("x-requested-with") != "receta":
            return JSONResponse({"error": "Petición no permitida."}, status_code=403)
        # Se rechaza por tamaño antes de leer el cuerpo.
        length = request.headers.get("content-length", "0")
        if "transfer-encoding" in request.headers or not length.isdigit():
            return JSONResponse({"error": "Petición no permitida."}, status_code=411)
        if int(length) > MAX_BODY_BYTES:
            return JSONResponse({"error": "La petición es demasiado grande."}, status_code=413)
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    # ── Estado del servicio (lo usa el chequeo de salud de Docker) ──────────
    @app.get("/health")
    async def health() -> dict[str, str | bool]:
        return {"status": "ok", "demo_mode": settings.demo_mode}

    app.state.flow = flow  # las pruebas lo usan para ejercitar la cancelación
    app.include_router(build_router(flow, tracer, session, settings.demo_mode))
    register_errors(app)
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app
