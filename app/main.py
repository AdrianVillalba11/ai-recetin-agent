"""Punto de entrada web. Las rutas del flujo se agregan en la spec 07."""

from fastapi import FastAPI

from app.config import Settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(title="De receta a mercado")

    # ── Estado del servicio (lo usa el chequeo de salud de Docker) ──────────
    @app.get("/health")
    async def health() -> dict[str, str | bool]:
        return {"status": "ok", "demo_mode": settings.demo_mode}

    return app


app = create_app()
