"""Flujo de una sesión (spec 07).

El orden de las etapas lo decide este código, no el modelo. El modelo solo
interpreta la receta y valida productos.
"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from enum import StrEnum

from app.checkout.guard import CheckoutGuard
from app.domain.errors import AppError, ApprovalInvalid, RappiUnavailable
from app.domain.models import (
    Address,
    CartLine,
    Clarification,
    ImagePart,
    Ingredient,
    OrderResult,
    Receipt,
    Recipe,
    StoreMatches,
    StorePlan,
    StoreResult,
)
from app.domain.ports import RappiGateway
from app.matching.matcher import Matcher, MatchReport
from app.optimizer.optimizer import rank_plans
from app.recipes.interpreter import RecipeInterpreter

# ── Topes (spec 07) ─────────────────────────────────────────────────────────
MAX_SEARCHES = 40  # por búsqueda de receta
PARALLEL_SEARCHES = 5
MAX_RECIPES = 10  # por sesión
TOP_STORES_TO_COMPLETE = 2


class State(StrEnum):
    NEW = "NEW"
    RECIPE_READY = "RECIPE_READY"
    SEARCHED = "SEARCHED"
    CART_READY = "CART_READY"
    APPROVED = "APPROVED"
    ORDERED = "ORDERED"
    DEMO_COMPLETE = "DEMO_COMPLETE"


class FlowError(AppError):
    """La acción no está permitida en el estado actual, o se superó un tope."""


class Flow:
    def __init__(
        self,
        gateway: RappiGateway,
        interpreter: RecipeInterpreter,
        matcher: Matcher,
        guard: CheckoutGuard,
    ) -> None:
        self._gateway = gateway
        self._interpreter = interpreter
        self._matcher = matcher
        self._guard = guard
        self._lock = asyncio.Lock()
        self._recipes_used = 0
        self._searches = 0

        # ── Estado de la sesión ─────────────────────────────────────────────
        self.state = State.NEW
        self.progress = ""
        self.recipe: Recipe | None = None
        self.plans: list[StorePlan] = []
        self.receipt: Receipt | None = None
        self.warnings: list[str] = []
        self._address: Address | None = None

    # ── Una operación a la vez ──────────────────────────────────────────────
    # Un doble clic no se encola: el segundo recibe un error de inmediato.
    @asynccontextmanager
    async def _busy(self, *allowed: State) -> AsyncIterator[None]:
        if self._lock.locked():
            raise FlowError("Hay una operación en curso. Espera a que termine.")
        async with self._lock:
            if allowed and self.state not in allowed:
                raise FlowError("Esa acción no está disponible en este paso.")
            try:
                yield
            finally:
                self.progress = ""

    def _drop_cart(self) -> None:
        """Cualquier cambio anterior al pago anula la aprobación (R3)."""
        self._guard.invalidate()
        self.receipt = None

    # ── 1. Receta ───────────────────────────────────────────────────────────
    async def interpret(self, text: str, image: ImagePart | None = None) -> Recipe | Clarification:
        async with self._busy():
            if self._recipes_used >= MAX_RECIPES:
                raise FlowError("Se alcanzó el máximo de recetas de esta sesión.")
            self._recipes_used += 1
            self.progress = "Leyendo la receta"
            result = await self._interpreter.interpret(text, image)
            if isinstance(result, Recipe):
                self._drop_cart()
                self.recipe, self.plans, self.warnings = result, [], []
                self.state = State.RECIPE_READY
            return result

    # ── 2. Lo que ya hay en casa ────────────────────────────────────────────
    async def set_owned(self, owned_ids: Sequence[str]) -> Recipe:
        async with self._busy(State.RECIPE_READY, State.SEARCHED, State.CART_READY, State.APPROVED):
            recipe = self._require_recipe()
            owned = set(owned_ids)
            ingredients = tuple(
                i.model_copy(update={"owned": i.id in owned}) for i in recipe.ingredients
            )
            self.recipe = recipe.model_copy(update={"ingredients": ingredients})
            self._drop_cart()
            self.plans = []
            self.state = State.RECIPE_READY
            return self.recipe

    # ── 3 a 6. Buscar, validar y elegir tienda ──────────────────────────────
    async def search(self) -> list[StorePlan]:
        async with self._busy(State.RECIPE_READY, State.SEARCHED, State.CART_READY, State.APPROVED):
            recipe = self._require_recipe()
            self._drop_cart()
            self._searches = 0
            wanted = [i for i in recipe.ingredients if not i.owned]
            if not wanted:
                raise FlowError("No hay ingredientes por comprar.")
            self._address = await self._gateway.active_address()

            # Primera ronda: una búsqueda por ingrediente.
            found = await self._search_many({i.id: i.search_query for i in wanted}, wanted)
            self.progress = "Validando productos"
            report = await self._matcher.match(wanted, found)
            stores = _merge(report, {})

            # Segunda ronda: solo lo rechazado, con la búsqueda que propuso el modelo.
            if report.retry_queries:
                retried = [i for i in wanted if i.id in report.retry_queries]
                found = await self._search_many(report.retry_queries, retried)
                self.progress = "Validando alternativas"
                stores = _merge(await self._matcher.match(retried, found), stores)

            # Completar las mejores tiendas: buscar dentro de ellas lo que falta.
            for plan in rank_plans(wanted, list(stores.values()), TOP_STORES_TO_COMPLETE):
                stores = await self._complete(plan, wanted, stores)

            self.plans = rank_plans(recipe.ingredients, list(stores.values()))
            self.state = State.SEARCHED
            return self.plans

    async def _search_many(
        self,
        queries: dict[str, str],
        ingredients: Sequence[Ingredient],
        store_id: int | None = None,
    ) -> dict[str, list[StoreResult]]:
        assert self._address is not None
        address = self._address
        limit = asyncio.Semaphore(PARALLEL_SEARCHES)
        names = {i.id: i.name for i in ingredients}
        # El tope se aplica antes de llamar: lo que no cabe queda como faltante.
        ids = [i.id for i in ingredients if i.id in queries][: MAX_SEARCHES - self._searches]
        self._searches += len(ids)

        async def one(ingredient_id: str) -> tuple[str, list[StoreResult]]:
            async with limit:
                self.progress = f"Buscando {names[ingredient_id]}"
                result = await self._gateway.search_market(
                    queries[ingredient_id], address, store_id
                )
                return ingredient_id, result

        return dict(await asyncio.gather(*(one(i) for i in ids)))

    async def _complete(
        self,
        plan: StorePlan,
        wanted: Sequence[Ingredient],
        stores: dict[int, StoreMatches],
    ) -> dict[int, StoreMatches]:
        missing = [i for i in wanted if i.id in plan.missing]
        if not missing or self._searches >= MAX_SEARCHES:
            return stores
        queries = {i.id: i.search_query for i in missing}
        found = await self._search_many(queries, missing, plan.store.store_id)
        self.progress = f"Completando en {plan.store.name}"
        # Por si la búsqueda trae otras tiendas, solo cuenta la que se completa.
        own = {
            key: [s for s in results if s.store_id == plan.store.store_id]
            for key, results in found.items()
        }
        return _merge(await self._matcher.match(missing, own), stores)

    # ── 7. Carrito y recibo ─────────────────────────────────────────────────
    async def create_cart(self, store_id: int, excluded: Sequence[str] = ()) -> Receipt:
        async with self._busy(State.SEARCHED, State.CART_READY, State.APPROVED):
            recipe = self._require_recipe()
            plan = next((p for p in self.plans if p.store.store_id == store_id), None)
            if plan is None or self._address is None:
                raise FlowError("Esa tienda no está entre las opciones.")
            self._drop_cart()
            self.state = State.SEARCHED

            # Dos ingredientes pueden usar el mismo producto: se suman las unidades.
            units: dict[str, int] = {}
            for match in plan.matches:
                if match.ingredient_id not in set(excluded):
                    product_id = match.product.product_id
                    units[product_id] = units.get(product_id, 0) + match.units
            if not units:
                raise FlowError("No queda ningún producto para el carrito.")
            lines = [CartLine(product_id=key, units=value) for key, value in units.items()]

            self.progress = "Armando el carrito"
            await self._gateway.create_cart(plan.store, lines, self._address.id)
            receipt = await self._gateway.view_cart(plan.store.store_type)
            if receipt.store_id != store_id:
                raise RappiUnavailable("El carrito no corresponde a la tienda elegida.")

            self.warnings = await self._warnings(recipe, receipt, set(units))
            self.receipt = receipt
            self.state = State.CART_READY
            return receipt

    # Avisos que el usuario debe ver antes de aprobar (R12, R13).
    async def _warnings(self, recipe: Recipe, receipt: Receipt, requested: set[str]) -> list[str]:
        warnings = []
        if requested - {line.product_id for line in receipt.lines}:
            warnings.append("Rappi no incluyó todos los productos pedidos. Revisa la lista.")
        if recipe.budget is not None and receipt.total > recipe.budget:
            over = receipt.total - recipe.budget
            warnings.append(f"El total supera tu presupuesto por $ {over:,}.".replace(",", "."))
        try:
            preferences = await self._gateway.preferences()
        except AppError:
            warnings.append("No se pudieron leer tus preferencias. Revisa alergias y etiquetas.")
            return warnings
        restrictions = preferences.get("allergies", []) + preferences.get(
            "dietetic_restrictions", []
        )
        if restrictions:
            warnings.append(
                f"Tienes registrado: {', '.join(restrictions)}. No podemos garantizarlo: "
                "revisa la etiqueta de cada producto."
            )
        return warnings

    def receipt_hash(self) -> str:
        return self._guard.receipt_hash(self._require_receipt())

    # ── 8. Aprobar y pagar ──────────────────────────────────────────────────
    async def approve(self, receipt_hash: str) -> None:
        async with self._busy(State.CART_READY, State.APPROVED):
            receipt = self._require_receipt()
            # La pantalla debe estar viendo el mismo recibo que el servidor.
            if self._guard.receipt_hash(receipt) != receipt_hash:
                raise ApprovalInvalid("El recibo cambió. Revísalo y apruébalo de nuevo.")
            self._guard.approve(receipt)
            self.state = State.APPROVED

    async def pay(self, receipt_hash: str) -> OrderResult:
        async with self._busy(State.APPROVED):
            self.progress = "Verificando el pedido"
            try:
                result = await self._guard.pay(receipt_hash)
            except AppError:
                # Si no se pudo pagar, se vuelve a pedir aprobación sobre el
                # carrito actual (A8).
                self.state = State.CART_READY
                await self._refresh_receipt()
                raise
            self.state = State.DEMO_COMPLETE if result.simulated else State.ORDERED
            return result

    async def _refresh_receipt(self) -> None:
        receipt = self._require_receipt()
        try:
            self.receipt = await self._gateway.view_cart(receipt.store_type)
        except AppError:
            self.receipt = None
            self.state = State.SEARCHED

    # ── Ayudas ──────────────────────────────────────────────────────────────
    def _require_recipe(self) -> Recipe:
        if self.recipe is None:
            raise FlowError("Primero escribe una receta.")
        return self.recipe

    def _require_receipt(self) -> Receipt:
        if self.receipt is None:
            raise FlowError("Primero arma el carrito.")
        return self.receipt


# ── Unir rondas de búsqueda ─────────────────────────────────────────────────
# Junta lo nuevo con lo ya encontrado en cada tienda.
def _merge(report: MatchReport, previous: dict[int, StoreMatches]) -> dict[int, StoreMatches]:
    merged = dict(previous)
    for entry in report.store_matches:
        known = merged.get(entry.store.store_id)
        if known is None:
            merged[entry.store.store_id] = entry
        else:
            merged[entry.store.store_id] = known.model_copy(
                update={"matches": known.matches + entry.matches}
            )
    return merged
