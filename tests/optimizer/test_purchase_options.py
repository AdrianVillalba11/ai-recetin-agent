"""Compra repartida entre tiendas y ajuste al presupuesto (spec 05)."""

from app.domain.models import (
    Ingredient,
    Match,
    MatchKind,
    Product,
    StoreMatches,
    StoreResult,
    Unit,
)
from app.optimizer.optimizer import purchase_options


def ingredient(name: str, optional: bool = False) -> Ingredient:
    return Ingredient(
        id=name, name=name, quantity=1, unit=Unit.UNIT, search_query=name, optional=optional
    )


def store(store_id: int, kind: str, **prices: int) -> StoreMatches:
    return StoreMatches(
        store=StoreResult(store_id=store_id, store_type=kind, name=f"T{store_id}"),
        matches=tuple(
            Match(
                ingredient_id=name,
                product=Product(product_id=f"{store_id}-{name}", name=name, price=price),
                units=1,
                kind=MatchKind.EXACT,
            )
            for name, price in prices.items()
        ),
    )


INGREDIENTS = [ingredient("a"), ingredient("b"), ingredient("c", optional=True)]


def test_combina_tiendas_cuando_una_no_tiene_todo() -> None:
    plans = purchase_options(
        INGREDIENTS, [store(1, "hiper", a=1000, c=1000), store(2, "market", b=1000)]
    )
    assert len(plans[0].parts) == 2 and plans[0].missing == ()


def test_una_sola_tienda_gana_si_tiene_lo_mismo() -> None:
    plans = purchase_options(
        INGREDIENTS,
        [store(1, "hiper", a=1000, b=1000, c=1000), store(2, "market", a=500, b=500)],
    )
    assert plans[0].id == "1"


def test_no_combina_dos_tiendas_del_mismo_tipo() -> None:
    plans = purchase_options(INGREDIENTS, [store(1, "hiper", a=1000), store(2, "hiper", b=1000)])
    assert all(len(plan.parts) == 1 for plan in plans)


def test_con_presupuesto_elige_lo_barato_y_deja_opcionales_fuera() -> None:
    candidates = [
        store(1, "hiper", a=20000, b=20000, c=9000),
        store(2, "market", a=8000),
    ]
    plan = purchase_options(INGREDIENTS, candidates, budget=40000)[0]
    assert not plan.over_budget
    assert plan.left_out == ("c",)
    assert plan.estimated_subtotal == 28000


def test_si_no_alcanza_lo_dice_sin_quitar_nada() -> None:
    plan = purchase_options(INGREDIENTS, [store(1, "hiper", a=20000, b=20000, c=900)], 10000)[0]
    assert plan.over_budget and plan.left_out == ()
