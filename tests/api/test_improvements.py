"""Edición de la receta, caché, cancelación, parciales y cambio de producto."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from app.domain.errors import LLMUnavailable
from app.domain.models import (
    Ingredient,
    Part,
    Product,
    StoreResult,
    Unit,
)
from app.domain.ports import SchemaT
from app.matching.matcher import MAX_ALTERNATIVES, Matcher
from tests.api.test_flow_end_to_end import RECIPE, AcceptingMatcher, build


def read(client: Any) -> dict[str, Any]:
    return client.post("/api/recipe", json={"text": "lasaña"}).json()


# ── Editar la receta ────────────────────────────────────────────────────────
def test_cambiar_porciones_reescala_las_cantidades(tmp_path: Path) -> None:
    client, _ = build(tmp_path)
    read(client)
    body = {"owned_ids": [], "servings": 12}
    recipe = client.put("/api/recipe/ingredients", json=body).json()["recipe"]
    assert recipe["servings"] == 12
    assert [i["quantity"] for i in recipe["ingredients"]] == [800, 1000, 1400]


def test_una_cantidad_escrita_se_respeta_y_se_topa(tmp_path: Path) -> None:
    client, _ = build(tmp_path)
    first = read(client)["recipe"]["ingredients"][0]["id"]
    for asked, kept in ((250, 250), (999_999, 20_000)):
        body = {"owned_ids": [], "quantities": {first: asked}}
        recipe = client.put("/api/recipe/ingredients", json=body).json()["recipe"]
        assert recipe["ingredients"][0]["quantity"] == kept


# ── Caché y dirección ───────────────────────────────────────────────────────
def test_repetir_la_busqueda_no_vuelve_a_consultar_rappi(tmp_path: Path) -> None:
    client, gateway = build(tmp_path)
    read(client)
    client.post("/api/search")
    calls = gateway.count("search_market")
    state = client.post("/api/search").json()
    assert gateway.count("search_market") == calls
    assert state["last_search"]["searches"] == 0 and state["last_search"]["cached"] > 0
    assert state["plans"]


def test_la_direccion_activa_se_muestra(tmp_path: Path) -> None:
    client, _ = build(tmp_path)
    label = client.get("/api/address").json()["address"]
    assert label and client.get("/api/state").json()["address"] == label


# ── Cancelar y cortar por tiempo ────────────────────────────────────────────
def test_cancelar_detiene_la_busqueda_en_curso(tmp_path: Path) -> None:
    client, gateway = build(tmp_path)

    async def scenario() -> None:
        flow = client.app.state.flow
        started = asyncio.Event()

        async def never(*args: Any, **kwargs: Any) -> Any:
            started.set()
            await asyncio.sleep(30)

        gateway.search_market = never  # type: ignore[method-assign]
        await flow.interpret("lasaña")
        running = asyncio.create_task(flow.search())
        await started.wait()
        flow.cancel()
        with pytest.raises(Exception, match="Cancelaste"):
            await running
        assert not flow.searching and flow.state == "RECIPE_READY"

    asyncio.run(scenario())


def test_si_se_acaba_el_tiempo_se_muestra_lo_encontrado(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, gateway = build(tmp_path)
    original = gateway.search_market

    async def slow(query: str, *args: Any, **kwargs: Any) -> Any:
        if "carne" in query:
            await asyncio.sleep(30)
        return await original(query, *args, **kwargs)

    monkeypatch.setattr(gateway, "search_market", slow)
    monkeypatch.setattr("app.orchestrator.flow.SEARCH_DEADLINE_SECONDS", 0.2)
    read(client)
    state = client.post("/api/search").json()
    assert state["plans"] and "cortó" in state["search_notice"]


# ── Un lote que falla ───────────────────────────────────────────────────────
class FailsOnSecondBatch(AcceptingMatcher):
    async def structured(
        self, system: str, content: Sequence[Part], schema: type[SchemaT]
    ) -> SchemaT:
        if "item6" in content[0].text:  # type: ignore[union-attr]
            raise LLMUnavailable("caído")
        return await super().structured(system, content, schema)


def ingredient(number: int) -> Ingredient:
    return Ingredient(
        id=f"item{number}", name="Carne molida", quantity=500, unit=Unit.GRAM, search_query="carne"
    )


def shelf(*prices: int) -> list[StoreResult]:
    products = tuple(
        Product(product_id=f"p{price}", name=f"Carne molida {price}", price=price,
                presentation="500 g")
        for price in prices
    )  # fmt: skip
    return [StoreResult(store_id=1, store_type="hiper", name="Uno", products=products)]


def test_si_falla_un_lote_los_demas_siguen() -> None:
    wanted = [ingredient(n) for n in range(1, 8)]
    report = asyncio.run(
        Matcher(FailsOnSecondBatch()).match(wanted, {i.id: shelf(100) for i in wanted})
    )
    assert report.failed == ("item6", "item7")
    assert len(report.store_matches[0].matches) == 5


def test_si_fallan_todos_los_lotes_se_informa_el_error() -> None:
    wanted = [ingredient(6)]
    with pytest.raises(LLMUnavailable):
        asyncio.run(Matcher(FailsOnSecondBatch()).match(wanted, {"item6": shelf(100)}))


# ── Cambiar de producto ─────────────────────────────────────────────────────
def test_las_alternativas_van_ordenadas_y_con_tope() -> None:
    report = asyncio.run(
        Matcher(AcceptingMatcher()).match(
            [ingredient(1)], {"item1": shelf(500, 100, 300, 200, 400)}
        )
    )
    match = report.store_matches[0].matches[0]
    assert match.product.price == 100
    assert [a.product.price for a in match.alternatives] == [200, 300, 400]
    assert len(match.alternatives) == MAX_ALTERNATIVES


def test_solo_se_puede_cambiar_por_un_producto_validado(tmp_path: Path) -> None:
    client, _ = build(tmp_path, recipe=RECIPE)
    read(client)
    plan = client.post("/api/search").json()["plans"][0]
    match = plan["parts"][0]["matches"][0]
    body = {"plan_id": plan["id"], "swaps": {match["ingredient_id"]: "inventado"}}
    assert client.post("/api/cart", json=body).status_code == 409


# ── Agotados ────────────────────────────────────────────────────────────────
def test_un_agotado_en_el_carrito_se_nombra_y_no_deja_aprobar(tmp_path: Path) -> None:
    client, gateway = build(tmp_path)
    read(client)
    plan = client.post("/api/search").json()["plans"][0]
    product = plan["parts"][0]["matches"][0]["product"]
    gateway.out_of_stock.add(product["product_id"])
    state = client.post("/api/cart", json={"plan_id": plan["id"]}).json()
    assert product["name"] in " ".join(state["warnings"])
    body = {"receipt_hash": state["receipts"][0]["hash"]}
    refused = client.post("/api/approve", json=body)
    assert refused.status_code == 409 and product["name"] in refused.json()["error"]
