"""Ordena las tiendas candidatas y arma los planes de compra (spec 05).

Función pura: no consulta Rappi ni al modelo, así el mismo insumo da siempre
el mismo resultado y se puede probar con tablas.
"""

from collections.abc import Sequence

from app.domain.models import Ingredient, Match, MatchKind, StoreMatches, StorePlan, StoreResult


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
