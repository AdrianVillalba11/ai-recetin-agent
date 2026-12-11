"""API de la pantalla (spec 07): traduce HTTP a pasos del flujo."""

import base64
import binascii
import logging
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.domain.errors import (
    AppError,
    ApprovalInvalid,
    LLMInvalidOutput,
    LLMUnavailable,
    PaymentError,
    PaymentOutcomeUnknown,
    RappiAuthRequired,
    RappiRateLimited,
    RappiUnavailable,
)
from app.domain.models import Clarification, ImagePart
from app.observability.tracer import JsonlTracer
from app.orchestrator.flow import Flow, FlowError
from app.rappi.session import RappiSession

logger = logging.getLogger(__name__)


# ── Cuerpos de las peticiones ───────────────────────────────────────────────
class Image(BaseModel):
    data_base64: str = Field(max_length=7_000_000)  # unos 5 MB de imagen
    media_type: str = Field(pattern=r"^image/(jpeg|png)$")


class RecipeBody(BaseModel):
    text: str = Field(default="", max_length=4000)
    image: Image | None = None


class OwnedBody(BaseModel):
    owned_ids: list[str] = Field(max_length=20)
    quantities: dict[str, float] = Field(default={}, max_length=20)
    servings: int | None = Field(default=None, ge=1, le=100)


class CartBody(BaseModel):
    plan_id: str = Field(max_length=60)
    excluded: list[str] = Field(default=[], max_length=20)
    swaps: dict[str, str] = Field(default={}, max_length=20)


class HashBody(BaseModel):
    receipt_hash: str = Field(max_length=128)


class ApproveBody(HashBody):
    accept_over_budget: bool = False


# ── Rutas ───────────────────────────────────────────────────────────────────
def build_router(
    flow: Flow, tracer: JsonlTracer, session: RappiSession | None, demo_mode: bool
) -> APIRouter:
    router = APIRouter()

    # Todo lo que la pantalla necesita para dibujarse.
    def snapshot() -> dict[str, Any]:
        return {
            "state": flow.state,
            "progress": flow.progress,
            "progress_done": flow.progress_done,
            "progress_total": flow.progress_total,
            "searching": flow.searching,
            "search_notice": flow.search_notice,
            "last_search": flow.last_search,
            "address": flow.address_label,
            "demo_mode": demo_mode,
            "authenticated": session is None or session.is_authenticated(),
            "recipe": flow.recipe,
            "plans": flow.plans,
            "receipts": [
                {
                    "receipt": receipt,
                    "hash": flow.receipt_hash(receipt),
                    "approved": flow.approved_store == receipt.store_id,
                    "order": flow.orders.get(receipt.store_id),
                }
                for receipt in flow.receipts
            ],
            "warnings": flow.warnings,
            "budget_notice": flow.budget_notice,
            "over_budget": flow.over_budget,
            "llm_cost_usd": round(tracer.cost_usd, 4),
        }

    @router.get("/api/state")
    async def state() -> dict[str, Any]:
        return snapshot()

    @router.post("/api/recipe")
    async def recipe(body: RecipeBody) -> dict[str, Any]:
        image = None
        if body.image:
            try:
                data = base64.b64decode(body.image.data_base64, validate=True)
            except binascii.Error:
                raise FlowError("La imagen no se pudo leer.") from None
            image = ImagePart(data=data, media_type=body.image.media_type)
        result = await flow.interpret(body.text, image)
        question = result.question if isinstance(result, Clarification) else None
        return snapshot() | {"question": question}

    @router.post("/api/reset")
    async def reset() -> dict[str, Any]:
        await flow.reset()
        return snapshot()

    @router.put("/api/recipe/ingredients")
    async def ingredients(body: OwnedBody) -> dict[str, Any]:
        await flow.edit(body.owned_ids, body.quantities, body.servings)
        return snapshot()

    @router.post("/api/search")
    async def search() -> dict[str, Any]:
        before = tracer.cost_usd
        await flow.search()
        if flow.last_search:
            flow.last_search["cost_usd"] = round(tracer.cost_usd - before, 4)
        return snapshot()

    @router.post("/api/cancel")
    async def cancel() -> dict[str, Any]:
        flow.cancel()
        return snapshot()

    @router.get("/api/address")
    async def address() -> dict[str, str]:
        return {"address": await flow.load_address()}

    @router.post("/api/cart")
    async def cart(body: CartBody) -> dict[str, Any]:
        await flow.create_cart(body.plan_id, body.excluded, body.swaps)
        return snapshot()

    @router.post("/api/approve")
    async def approve(body: ApproveBody) -> dict[str, Any]:
        await flow.approve(body.receipt_hash, body.accept_over_budget)
        return snapshot()

    @router.post("/api/pay")
    async def pay(body: HashBody) -> dict[str, Any]:
        await flow.pay(body.receipt_hash)
        return snapshot()

    # ── Login con Rappi ─────────────────────────────────────────────────────
    @router.get("/auth/login")
    async def login() -> RedirectResponse:
        url = await session.start_login() if session else None
        return RedirectResponse(url or "/")

    @router.get("/auth/callback")
    async def callback(code: str, state: str, iss: str | None = None) -> RedirectResponse:
        if session:
            await session.finish_login(code, state, iss)
        return RedirectResponse("/")

    return router


# ── Errores a mensajes claros ───────────────────────────────────────────────
# El orden importa: primero los casos más específicos.
_ERRORS: list[tuple[type[AppError], int, str]] = [
    (PaymentOutcomeUnknown, 502, ""),
    (RappiAuthRequired, 401, "Inicia sesión en Rappi para continuar."),
    (RappiRateLimited, 429, "Rappi pide esperar un momento. Intenta de nuevo en un minuto."),
    (RappiUnavailable, 502, "Rappi no respondió como esperábamos. Intenta de nuevo."),
    (LLMUnavailable, 503, "El asistente no está disponible. Intenta de nuevo."),
    (LLMInvalidOutput, 502, "No pude interpretar la respuesta. Intenta con otras palabras."),
    (ApprovalInvalid, 409, ""),
    (FlowError, 409, ""),
]
_PAYMENT_MESSAGES = {
    "user_has_debt": "Tienes un pago pendiente en Rappi. No se hizo el pedido.",
    "payment_method_not_chargeable": "Ese método no se puede cobrar desde aquí.",
    "payment_method_unconfirmed": "No se pudo confirmar el método de pago.",
    "payment_method_challenge_required": "La tarjeta pide una verificación que hace Rappi.",
}


def register_errors(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle(request: Request, error: AppError) -> JSONResponse:
        if isinstance(error, PaymentError):
            message = _PAYMENT_MESSAGES.get(error.code, "No se pudo pagar. No se hizo el pedido.")
            return JSONResponse(
                {"error": message, "url": error.url, "amount": error.amount}, status_code=402
            )
        for kind, status, text in _ERRORS:
            if isinstance(error, kind):
                # Un texto vacío significa que el mensaje del error ya es para el usuario.
                return JSONResponse({"error": text or str(error)}, status_code=status)
        logger.error("Error sin traducir: %s", type(error).__name__)
        return JSONResponse({"error": "Algo falló. Intenta de nuevo."}, status_code=500)
