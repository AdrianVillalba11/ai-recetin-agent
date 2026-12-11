"""Ordena las tiendas candidatas y arma los planes de compra (spec 05).

Función pura: no consulta Rappi ni al modelo, así el mismo insumo da siempre
el mismo resultado y se puede probar con tablas.
"""

from collections.abc import Sequence
from itertools import combinations

from app.domain.models import (
    Ingredient,
    Match,
    MatchKind,
    PurchasePlan,
    StoreMatches,
    StorePlan,
    StoreResult,
)

# Colchón por tienda para envío y servicio al comparar con el presupuesto. Los
# valores reales solo se conocen al armar el carrito.
FEE_RESERVE = 5000


# ── Criterios auxiliares ────────────────────────────────────────────────────
# Costo de un producto elegido: precio por paquetes, en pesos enteros.
def _cost(match: Match) -> int:
    return match.product.price * match.units


# Elige entre dos productos para el mismo ingrediente: exacto antes que
# sustituto, luego el más barato. El resto de la clave solo rompe empates para
# que el orden de llegada nunca influya.
def _match_key(match: Match) -> tuple[bool, int, str, str]:
    return (
        match.kind is MatchKind.SUBSTITUTE,
        _cost(match),
        match.product.product_id,
        match.model_dump_json(),
    )


# ── Unión de tiendas repetidas ──────────────────────────────────────────────
# Una tienda puede llegar en varias entradas; se juntan porque es un solo
# carrito y no debe ofrecerse dos veces al usuario.
def _merge_store(stores: Sequence[StoreResult]) -> StoreResult:
    # Representante fijo (no el primero que llegó); basta que una entrada
    # indique entrega inmediata para conservarla.
    base = min(stores, key=lambda s: s.model_dump_json())
    return base.model_copy(update={"delivery_now": any(s.delivery_now for s in stores)})


# ── Plan de una tienda ──────────────────────────────────────────────────────
# Cruza lo conseguido con lo que falta comprar. Lo que el usuario ya tiene o no
# está en la receta se descarta, para no cobrarlo.
def _build_plan(entries: Sequence[StoreMatches], needed: Sequence[str]) -> StorePlan:
    best: dict[str, Match] = {}
    for match in sorted((m for e in entries for m in e.matches), key=_match_key):
        best.setdefault(match.ingredient_id, match)

    # Se recorre en orden de id para que la salida no dependa de la entrada.
    matches = tuple(best[i] for i in needed if i in best)
    return StorePlan(
        store=_merge_store([e.store for e in entries]),
        matches=matches,
        missing=tuple(i for i in needed if i not in best),
        estimated_subtotal=sum(_cost(m) for m in matches),
    )


# ── Orden de preferencia ────────────────────────────────────────────────────
# La tupla replica los cinco criterios del spec, en su orden. Se niega lo que
# es "más es mejor" para poder ordenar de menor a mayor.
def _rank_key(plan: StorePlan, mandatory: frozenset[str]) -> tuple[int, bool, int, int, int]:
    return (
        -sum(m.ingredient_id in mandatory for m in plan.matches),
        not plan.store.delivery_now,
        sum(m.kind is MatchKind.SUBSTITUTE for m in plan.matches),
        plan.estimated_subtotal,
        plan.store.store_id,
    )


# ── Función pública ─────────────────────────────────────────────────────────
def rank_plans(
    ingredients: Sequence[Ingredient],
    candidates: Sequence[StoreMatches],
    limit: int = 3,
) -> list[StorePlan]:
    """Devuelve hasta `limit` planes, del mejor al peor, uno por tienda."""
    # Solo se compra lo que no hay en casa; los obligatorios deciden cobertura.
    needed = sorted(i.id for i in ingredients if not i.owned)
    mandatory = frozenset(i.id for i in ingredients if not i.owned and not i.optional)

    # Agrupa por tienda antes de evaluar.
    by_store: dict[int, list[StoreMatches]] = {}
    for candidate in candidates:
        by_store.setdefault(candidate.store.store_id, []).append(candidate)

    # Una tienda sin nada que comprar no es una opción: se descarta sin error.
    plans = [_build_plan(entries, needed) for entries in by_store.values()]
    ranked = sorted((p for p in plans if p.matches), key=lambda p: _rank_key(p, mandatory))

    # Un límite negativo no debe recortar desde el final de la lista.
    return ranked[: max(limit, 0)]


# ── Compra repartida entre dos tiendas ──────────────────────────────────────
# Cada tienda es un carrito y un cobro aparte en Rappi, y los carritos se
# distinguen por el tipo de tienda: dos del mismo tipo no se pueden combinar.
def _assign(
    stores: Sequence[StorePlan], needed: Sequence[str], cheapest: bool
) -> dict[str, tuple[int, Match]]:
    """Reparte los ingredientes. La primera tienda es la preferida."""
    chosen: dict[str, tuple[int, Match]] = {}
    for ingredient_id in needed:
        options = [
            (position, match)
            for position, store in enumerate(stores)
            for match in store.matches
            if match.ingredient_id == ingredient_id
        ]
        if options:
            # Normal: exacto, luego la tienda preferida (se concentra la compra).
            # Para ajustarse al presupuesto: el más barato, esté donde esté.
            chosen[ingredient_id] = min(
                options,
                key=lambda option: (
                    (_cost(option[1]), option[0])
                    if cheapest
                    else (option[1].kind is MatchKind.SUBSTITUTE, option[0], _cost(option[1]))
                ),
            )
    return chosen


def _estimate(chosen: dict[str, tuple[int, Match]]) -> int:
    """Productos más el colchón de envío y servicio de cada tienda usada."""
    stores = {position for position, _ in chosen.values()}
    return sum(_cost(match) for _, match in chosen.values()) + FEE_RESERVE * len(stores)


def _purchase(
    stores: Sequence[StorePlan],
    needed: Sequence[str],
    optional: frozenset[str],
    budget: int | None,
) -> PurchasePlan | None:
    chosen = _assign(stores, needed, cheapest=False)
    left_out: list[str] = []

    # ── Ajuste al presupuesto ───────────────────────────────────────────────
    # Primero se cambia a lo más barato; si no basta, se quitan opcionales, del
    # más caro al más barato. Si ni así alcanza, no se quita nada y se avisa.
    over = budget is not None and _estimate(chosen) > budget
    if budget is not None and over:
        chosen = _assign(stores, needed, cheapest=True)
        trimmed = dict(chosen)
        extras = sorted(
            (i for i in trimmed if i in optional), key=lambda i: (-_cost(trimmed[i][1]), i)
        )
        removed = []
        for ingredient_id in extras:
            if _estimate(trimmed) <= budget:
                break
            del trimmed[ingredient_id]
            removed.append(ingredient_id)
        over = _estimate(trimmed) > budget
        if not over:
            chosen, left_out = trimmed, removed

    # Si alguna tienda no aporta nada, es lo mismo que una combinación menor.
    if not chosen or {position for position, _ in chosen.values()} != set(range(len(stores))):
        return None
    parts = tuple(
        StoreMatches(
            store=store.store,
            matches=tuple(m for i, (p, m) in sorted(chosen.items()) if p == position),
        )
        for position, store in enumerate(stores)
    )
    return PurchasePlan(
        id="-".join(str(store.store.store_id) for store in stores),
        parts=parts,
        missing=tuple(i for i in needed if i not in chosen and i not in left_out),
        left_out=tuple(sorted(left_out)),
        estimated_subtotal=sum(_cost(match) for _, match in chosen.values()),
        over_budget=over,
    )


def purchase_options(
    ingredients: Sequence[Ingredient],
    candidates: Sequence[StoreMatches],
    budget: int | None = None,
    limit: int = 3,
) -> list[PurchasePlan]:
    """Mejores formas de comprar, en una o dos tiendas.

    Orden: más obligatorios, dentro del presupuesto, más ingredientes, menos
    tiendas, entrega inmediata, menos sustitutos y menor precio.
    """
    needed = sorted(i.id for i in ingredients if not i.owned)
    optional = frozenset(i.id for i in ingredients if i.optional)
    singles = rank_plans(ingredients, candidates, limit=len(candidates))
    groups: list[tuple[StorePlan, ...]] = [(store,) for store in singles]
    groups += [
        (first, second)
        for first, second in combinations(singles, 2)
        if first.store.store_type != second.store.store_type
    ]
    plans = [p for g in groups if (p := _purchase(g, needed, optional, budget)) is not None]

    def key(plan: PurchasePlan) -> tuple[int, bool, int, int, bool, int, int, str]:
        matches = [m for part in plan.parts for m in part.matches]
        return (
            -sum(m.ingredient_id not in optional for m in matches),
            plan.over_budget,
            -len(matches),
            len(plan.parts),
            not all(part.store.delivery_now for part in plan.parts),
            sum(m.kind is MatchKind.SUBSTITUTE for m in matches),
            plan.estimated_subtotal,
            plan.id,
        )

    ranked = sorted(plans, key=key)
    best = ranked[: max(limit, 0)]
    # Si lo más completo se pasa, igual se ofrece la mejor opción que sí alcanza.
    if budget is not None and best and all(p.over_budget for p in best):
        affordable = next((p for p in ranked if not p.over_budget), None)
        if affordable is not None:
            best = [*best[:-1], affordable]
    return best
