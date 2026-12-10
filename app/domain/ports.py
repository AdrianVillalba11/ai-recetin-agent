"""Puertos: las interfaces que conectan los módulos entre sí.

Cada módulo depende de estas definiciones y no de la implementación de otro.
Eso permite desarrollarlos en paralelo y probarlos con dobles.
"""

from collections.abc import Sequence
from typing import Protocol, TypeVar

from pydantic import BaseModel

from app.domain.models import (
    ActiveOrder,
    Address,
    CartLine,
    OrderResult,
    Part,
    Receipt,
    StoreResult,
)

SchemaT = TypeVar("SchemaT", bound=BaseModel)


# ── Rappi (lo implementa app/rappi) ─────────────────────────────────────────
class RappiGateway(Protocol):
    async def active_address(self) -> Address: ...

    async def preferences(self) -> dict[str, list[str]]: ...

    async def search_market(
        self, query: str, address: Address, store_id: int | None = None
    ) -> list[StoreResult]: ...

    async def create_cart(
        self, store: StoreResult, lines: Sequence[CartLine], address_id: int
    ) -> None: ...

    async def view_cart(self, store_type: str) -> Receipt: ...

    async def active_orders(self) -> list[ActiveOrder]: ...

    async def place_order(self, store_type: str) -> OrderResult:
        """Cobra de verdad. Solo la usa app/checkout."""
        ...


# ── Modelo de lenguaje (lo implementa app/llm) ──────────────────────────────
class LLMClient(Protocol):
    async def structured(
        self, system: str, content: Sequence[Part], schema: type[SchemaT]
    ) -> SchemaT:
        """Devuelve una respuesta ya validada contra `schema`."""
        ...


# ── Trazas (lo implementa app/observability) ────────────────────────────────
class Tracer(Protocol):
    def record(
        self, stage: str, name: str, duration_ms: float, ok: bool, **details: str | int | float
    ) -> None:
        """Registra un paso. Nunca recibe direcciones, tarjetas ni tokens."""
        ...
