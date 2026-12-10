"""Pruebas del optimizador de tienda (spec 05), escritas desde la aceptación."""

from itertools import permutations

import pytest

from app.domain.models import (
    Ingredient,
    Match,
    MatchKind,
    Product,
    StoreMatches,
    StorePlan,
    StoreResult,
    Unit,
)
from app.optimizer.optimizer import rank_plans


# ── Constructores de datos ──────────────────────────────────────────────────
# Reducen cada caso a lo que de verdad cambia entre una tienda y otra.
def ingredient(id: str, optional: bool = False, owned: bool = False) -> Ingredient:
    return Ingredient(
        id=id,
        name=id,
        quantity=1,
        unit=Unit.UNIT,
        search_query=id,
        optional=optional,
        owned=owned,
    )


def match(
    ingredient_id: str,
    price: int = 1000,
    units: int = 1,
    kind: MatchKind = MatchKind.EXACT,
    product_id: str | None = None,
) -> Match:
    product = Product(
        product_id=product_id or f"p-{ingredient_id}", name=ingredient_id, price=price
    )
    return Match(ingredient_id=ingredient_id, product=product, units=units, kind=kind)


def sub(ingredient_id: str, price: int = 1000) -> Match:
    return match(ingredient_id, price=price, kind=MatchKind.SUBSTITUTE)


def store(store_id: int, *matches: Match, now: bool = False) -> StoreMatches:
    result = StoreResult(
        store_id=store_id, store_type="hiper", name=f"s{store_id}", delivery_now=now
    )
    return StoreMatches(store=result, matches=matches)


def ids(plans: list[StorePlan]) -> list[int]:
    return [plan.store.store_id for plan in plans]


INGREDIENTS = [ingredient("a"), ingredient("b"), ingredient("c", optional=True)]


# ── Tabla de desempates (A7) ────────────────────────────────────────────────
# En cada caso la tienda 2 gana por un solo criterio y pierde en los siguientes,
# lo que demuestra además la prioridad entre criterios.
@pytest.mark.parametrize(
    "loser, winner",
    [
        pytest.param(
            store(1, match("a", price=1), now=True),
            store(2, sub("a", price=9000), sub("b", price=9000)),
            id="more_mandatory_covered",
        ),
        pytest.param(
            store(1, match("a"), match("c")),
            store(2, match("a"), match("b")),
            id="optional_does_not_count_as_mandatory",
        ),
        pytest.param(
            store(1, match("a", price=1)),
            store(2, sub("a", price=9000), now=True),
            id="delivery_now",
        ),
        pytest.param(
            store(1, sub("a", price=1)),
            store(2, match("a", price=9000)),
            id="fewer_substitutes",
        ),
        pytest.param(
            store(1, match("a", price=1000, units=3)),
            store(2, match("a", price=2000, units=1)),
            id="lower_subtotal_counts_units",
        ),
        pytest.param(store(3, match("a")), store(2, match("a")), id="lower_store_id"),
    ],
)
def test_tie_break(loser: StoreMatches, winner: StoreMatches) -> None:
    for candidates in permutations([loser, winner]):
        assert ids(rank_plans(INGREDIENTS, candidates))[0] == 2


# ── Contenido del plan ──────────────────────────────────────────────────────
# Faltantes (incluidos los opcionales), subtotal y exclusión de lo que ya hay.
def test_missing_includes_optional_and_subtotal_multiplies_units() -> None:
    (plan,) = rank_plans(INGREDIENTS, [store(1, match("a", price=1500, units=2))])
    assert plan.missing == ("b", "c")
    assert plan.estimated_subtotal == 3000


def test_owned_ingredients_are_neither_bought_nor_missing() -> None:
    ingredients = [ingredient("a"), ingredient("b", owned=True), ingredient("c", owned=True)]
    (plan,) = rank_plans(ingredients, [store(1, match("a"), match("b"))])
    assert [m.ingredient_id for m in plan.matches] == ["a"]
    assert plan.missing == ()
    assert plan.estimated_subtotal == 1000


def test_matches_for_unknown_ingredients_are_ignored() -> None:
    (plan,) = rank_plans([ingredient("a")], [store(1, match("a"), match("zzz"))])
    assert [m.ingredient_id for m in plan.matches] == ["a"]


# ── Casos sin cobertura y límite ────────────────────────────────────────────
@pytest.mark.parametrize(
    "ingredients, candidates",
    [
        pytest.param(INGREDIENTS, [], id="no_stores"),
        pytest.param(INGREDIENTS, [store(1), store(2)], id="no_matches"),
        pytest.param([ingredient("a", owned=True)], [store(1, match("a"))], id="all_owned"),
    ],
)
def test_no_coverage_returns_empty_list(
    ingredients: list[Ingredient], candidates: list[StoreMatches]
) -> None:
    assert rank_plans(ingredients, candidates) == []


@pytest.mark.parametrize(
    "limit, expected", [(3, [1, 2, 3]), (1, [1]), (10, [1, 2, 3, 4]), (0, []), (-1, [])]
)
def test_limit(limit: int, expected: list[int]) -> None:
    candidates = [store(i, match("a")) for i in (4, 2, 3, 1)]
    assert ids(rank_plans(INGREDIENTS, candidates, limit=limit)) == expected


def test_default_limit_is_three() -> None:
    candidates = [store(i, match("a")) for i in range(1, 6)]
    assert ids(rank_plans(INGREDIENTS, candidates)) == [1, 2, 3]


# ── Independencia del orden y tiendas repetidas ─────────────────────────────
def test_result_does_not_depend_on_input_order() -> None:
    candidates = [
        store(1, match("a"), sub("b")),
        store(2, match("b"), match("a"), now=True),
        store(3, match("c"), match("a")),
    ]
    expected = rank_plans(INGREDIENTS, candidates)
    for ingredients in permutations(INGREDIENTS):
        for shuffled in permutations(candidates):
            reordered = [
                StoreMatches(store=c.store, matches=tuple(reversed(c.matches))) for c in shuffled
            ]
            assert rank_plans(ingredients, reordered) == expected


def test_repeated_store_is_merged_into_one_plan() -> None:
    candidates = [
        store(1, sub("a", price=10), match("b")),
        store(1, match("a", price=500), now=True),
    ]
    for shuffled in permutations(candidates):
        (plan,) = rank_plans(INGREDIENTS, shuffled)
        assert plan.store.delivery_now
        assert [(m.ingredient_id, m.kind) for m in plan.matches] == [
            ("a", MatchKind.EXACT),
            ("b", MatchKind.EXACT),
        ]
        assert plan.estimated_subtotal == 1500


@pytest.mark.parametrize(
    "first, second, chosen",
    [
        pytest.param(
            match("a", price=900, product_id="x"),
            match("a", price=500, units=2, product_id="y"),
            "x",
            id="cheaper_total",
        ),
        pytest.param(
            match("a", product_id="y"), match("a", product_id="x"), "x", id="lower_product_id"
        ),
    ],
)
def test_repeated_ingredient_keeps_one_match(first: Match, second: Match, chosen: str) -> None:
    for matches in permutations([first, second]):
        (plan,) = rank_plans(INGREDIENTS, [store(1, *matches)])
        assert [m.product.product_id for m in plan.matches] == [chosen]
