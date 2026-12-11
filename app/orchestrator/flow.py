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
    PurchasePlan,
    Receipt,
    Recipe,
    StoreMatches,
    StorePlan,
    StoreResult,
)
from app.domain.ports import RappiGateway
from app.matching.matcher import Matcher, MatchReport
from app.optimizer.optimizer import FEE_RESERVE, purchase_options, rank_plans
from app.recipes.interpreter import RecipeInterpreter

# ── Topes (spec 07) ─────────────────────────────────────────────────────────
MAX_SEARCHES = 50  # por búsqueda de receta
PARALLEL_SEARCHES = 5
MAX_RECIPES = 10  # por sesión
MAX_SEARCH_RUNS = 20  # búsquedas completas por sesión: acotan el gasto
TOP_STORES_TO_COMPLETE = 2
SEARCH_DEADLINE_SECONDS = 180.0  # una búsqueda completa nunca espera más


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
        self._search_runs = 0
        self._searches = 0
        self._limit = asyncio.Semaphore(PARALLEL_SEARCHES)

        # ── Estado de la sesión ─────────────────────────────────────────────
        self.state = State.NEW
        self.progress = ""
        self.recipe: Recipe | None = None
        self.plans: list[PurchasePlan] = []
        self.receipts: list[Receipt] = []  # uno por tienda
        self.orders: dict[int, OrderResult] = {}  # por id de tienda, ya pagadas
        self._approved: int | None = None  # tienda del recibo aprobado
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
        self.receipts, self.orders, self._approved = [], {}, None

    def _no_partial_order(self) -> None:
        """Rehacer el carrito tras pagar una tienda podría pedir dos veces lo mismo."""
        if self.orders and self.state not in (State.ORDERED, State.DEMO_COMPLETE):
            raise FlowError("Ya pagaste una tienda de esta compra. Paga las demás.")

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

    # ── Empezar de nuevo ────────────────────────────────────────────────────
    # Borra la compra en pantalla. Los topes de la sesión no se reinician y el
    # carrito que ya exista en Rappi no se toca.
    async def reset(self) -> None:
        async with self._busy():
            self._drop_cart()
            self.recipe, self.plans, self.warnings = None, [], []
            self.state = State.NEW

    # ── 2. Lo que ya hay en casa ────────────────────────────────────────────
    async def set_owned(self, owned_ids: Sequence[str]) -> Recipe:
        async with self._busy(State.RECIPE_READY, State.SEARCHED, State.CART_READY, State.APPROVED):
            recipe = self._require_recipe()
            self._no_partial_order()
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
    async def search(self) -> list[PurchasePlan]:
        async with self._busy(State.RECIPE_READY, State.SEARCHED, State.CART_READY, State.APPROVED):
            recipe = self._require_recipe()
            self._no_partial_order()
            self._drop_cart()
            if self._search_runs >= MAX_SEARCH_RUNS:
                raise FlowError("Se alcanzó el máximo de búsquedas de esta sesión.")
            self._search_runs += 1
            self._searches = 0
            self._limit = asyncio.Semaphore(PARALLEL_SEARCHES)  # compartido por tiendas
            wanted = [i for i in recipe.ingredients if not i.owned]
            if not wanted:
                raise FlowError("No hay ingredientes por comprar.")
            self.plans, self.state = [], State.RECIPE_READY
            try:
                async with asyncio.timeout(SEARCH_DEADLINE_SECONDS):
                    stores = await self._collect(wanted)
            except TimeoutError:
                raise FlowError(
                    "La búsqueda tardó demasiado y se detuvo. Espera un minuto e intenta de nuevo."
                ) from None
            self.plans = purchase_options(recipe.ingredients, list(stores.values()), recipe.budget)
            self.state = State.SEARCHED
            return self.plans

    async def _collect(self, wanted: Sequence[Ingredient]) -> dict[int, StoreMatches]:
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
        best = rank_plans(wanted, list(stores.values()), TOP_STORES_TO_COMPLETE)
        for report in await asyncio.gather(*(self._complete(p, wanted) for p in best)):
            stores = _merge(report, stores)
        return stores

    async def _search_many(
        self,
        queries: dict[str, str],
        ingredients: Sequence[Ingredient],
        store_id: int | None = None,
    ) -> dict[str, list[StoreResult]]:
        assert self._address is not None
        address = self._address
        limit = self._limit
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
    ) -> MatchReport:
        missing = [i for i in wanted if i.id in plan.missing]
        if not missing or self._searches >= MAX_SEARCHES:
            return MatchReport()
        queries = {i.id: i.search_query for i in missing}
        found = await self._search_many(queries, missing, plan.store.store_id)
        self.progress = f"Completando en {plan.store.name}"
        # Por si la búsqueda trae otras tiendas, solo cuenta la que se completa.
        own = {
            key: [s for s in results if s.store_id == plan.store.store_id]
            for key, results in found.items()
        }
        return await self._matcher.match(missing, own)

    # ── Presupuesto ─────────────────────────────────────────────────────────
    @property
    def budget_notice(self) -> str | None:
        """Cuando ninguna opción alcanza, dice cuánto costaría la más barata."""
        budget = self.recipe.budget if self.recipe else None
        if budget is None or not self.plans or not all(p.over_budget for p in self.plans):
            return None
        cost, count = min(
            (
                p.estimated_subtotal + FEE_RESERVE * len(p.parts),
                sum(len(part.matches) for part in p.parts),
            )
            for p in self.plans
        )
        return (
            f"Con {_pesos(budget)} no alcanza. La opción más barata de estas trae {count} "
            f"productos y cuesta cerca de {_pesos(cost)} con envío y servicio estimados."
        )

    @property
    def over_budget(self) -> int:
        """Cuánto se pasan del presupuesto los recibos reales (0 si no se pasan)."""
        budget = self.recipe.budget if self.recipe else None
        if budget is None:
            return 0
        return max(sum(r.total for r in self.receipts) - budget, 0)

    # ── 7. Carritos y recibos ───────────────────────────────────────────────
    async def create_cart(self, plan_id: str, excluded: Sequence[str] = ()) -> list[Receipt]:
        async with self._busy(State.SEARCHED, State.CART_READY, State.APPROVED):
            recipe = self._require_recipe()
            self._no_partial_order()
            plan = next((p for p in self.plans if p.id == plan_id), None)
            if plan is None or self._address is None:
                raise FlowError("Esa opción no está disponible.")
            self._drop_cart()
            self.state = State.SEARCHED

            carts = []
            for part in plan.parts:
                # Dos ingredientes pueden usar el mismo producto: se suman.
                units: dict[str, int] = {}
                for match in part.matches:
                    if match.ingredient_id not in set(excluded):
                        product_id = match.product.product_id
                        units[product_id] = units.get(product_id, 0) + match.units
                if units:
                    carts.append((part.store, units))
            if not carts:
                raise FlowError("No queda ningún producto para el carrito.")

            # Primero se arman todos y después se leen: si uno borrara a otro,
            # la lectura falla en vez de mostrar un recibo que ya no existe.
            self.progress = "Armando el carrito"
            for store, units in carts:
                lines = [CartLine(product_id=key, units=value) for key, value in units.items()]
                await self._gateway.create_cart(store, lines, self._address.id)
            receipts = []
            for store, _ in carts:
                receipt = await self._gateway.view_cart(store.store_type)
                if receipt.store_id != store.store_id:
                    raise RappiUnavailable("El carrito no corresponde a la tienda elegida.")
                receipts.append(receipt)

            requested = [set(units) for _, units in carts]
            self.warnings = await self._warnings(recipe, receipts, requested)
            self.receipts = receipts
            self.state = State.CART_READY
            return receipts

    # Avisos que el usuario debe ver antes de aprobar (R12, R13).
    async def _warnings(
        self, recipe: Recipe, receipts: list[Receipt], requested: list[set[str]]
    ) -> list[str]:
        warnings = []
        if any(
            wanted - {line.product_id for line in receipt.lines}
            for receipt, wanted in zip(receipts, requested, strict=True)
        ):
            warnings.append("Rappi no incluyó todos los productos pedidos. Revisa la lista.")
        total = sum(receipt.total for receipt in receipts)
        if recipe.budget is not None and total > recipe.budget:
            over = total - recipe.budget
            warnings.append(f"El total supera tu presupuesto por {_pesos(over)}.")
        if len(receipts) > 1:
            warnings.append(
                "Son pedidos separados: cada tienda se aprueba, se paga y se entrega aparte."
            )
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

    def receipt_hash(self, receipt: Receipt) -> str:
        return self._guard.receipt_hash(receipt)

    # ── 8. Aprobar y pagar, una tienda a la vez ─────────────────────────────
    def _pending(self, receipt_hash: str) -> Receipt:
        # La pantalla debe estar viendo el mismo recibo que el servidor.
        for receipt in self.receipts:
            if receipt.store_id not in self.orders:
                if self._guard.receipt_hash(receipt) == receipt_hash:
                    return receipt
        raise ApprovalInvalid("El recibo cambió. Revísalo y apruébalo de nuevo.")

    async def approve(self, receipt_hash: str, accept_over_budget: bool = False) -> None:
        async with self._busy(State.CART_READY, State.APPROVED):
            receipt = self._pending(receipt_hash)
            if self.over_budget and not accept_over_budget:
                raise ApprovalInvalid(
                    f"La compra supera tu presupuesto por {_pesos(self.over_budget)}. "
                    "Confirma que aceptas pagarlo."
                )
            self._guard.approve(receipt)
            self._approved = receipt.store_id
            self.state = State.APPROVED

    @property
    def approved_store(self) -> int | None:
        return self._approved if self.state == State.APPROVED else None

    async def pay(self, receipt_hash: str) -> OrderResult:
        async with self._busy(State.APPROVED):
            receipt = self._pending(receipt_hash)
            if receipt.store_id != self._approved:
                raise ApprovalInvalid("Aprueba este recibo antes de pagarlo.")
            self.progress = "Verificando el pedido"
            try:
                result = await self._guard.pay(receipt_hash)
            except AppError:
                # Si no se pudo pagar, se vuelve a pedir aprobación sobre el
                # carrito actual (A8).
                self.state = State.CART_READY
                await self._refresh_receipt(receipt)
                raise
            self.orders[receipt.store_id] = result
            if len(self.orders) < len(self.receipts):
                self.state = State.CART_READY
            else:
                self.state = State.DEMO_COMPLETE if result.simulated else State.ORDERED
            return result

    async def _refresh_receipt(self, old: Receipt) -> None:
        position = self.receipts.index(old)
        try:
            self.receipts[position] = await self._gateway.view_cart(old.store_type)
        except AppError:
            del self.receipts[position]
            if not self.receipts:
                self.state = State.SEARCHED

    # ── Ayudas ──────────────────────────────────────────────────────────────
    def _require_recipe(self) -> Recipe:
        if self.recipe is None:
            raise FlowError("Primero escribe una receta.")
        return self.recipe


def _pesos(value: int) -> str:
    return f"$ {value:,}".replace(",", ".")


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
