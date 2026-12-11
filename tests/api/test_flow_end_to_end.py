"""Flujo completo por la API con Rappi simulado y modelos guionados (spec 07)."""

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.domain.errors import LLMUnavailable
from app.domain.models import Part, TextPart
from app.domain.ports import SchemaT
from app.llm.scripted import ScriptedLLM
from app.main import create_app
from app.observability.tracer import JsonlTracer
from app.rappi.fake import FakeRappiGateway

HEADERS = {"X-Requested-With": "receta"}

# ── Guion de la receta ──────────────────────────────────────────────────────
RECIPE = {
    "kind": "recipe",
    "title": "Lasaña",
    "servings": 6,
    "budget": None,
    "question": None,
    "ingredients": [
        {"name": "Pasta para lasaña", "quantity": 400, "unit": "g",
         "search_query": "lasana pasta", "optional": False},
        {"name": "Queso mozzarella", "quantity": 500, "unit": "g",
         "search_query": "mozzarella queso", "optional": False},
        {"name": "Carne molida", "quantity": 700, "unit": "g",
         "search_query": "carne molida", "optional": False},
    ],
}  # fmt: skip


class AcceptingMatcher:
    """Acepta los candidatos cuyo nombre contiene el ingrediente pedido."""

    async def structured(
        self, system: str, content: Sequence[Part], schema: type[SchemaT]
    ) -> SchemaT:
        part = content[0]
        assert isinstance(part, TextPart)
        verdicts = []
        for node in _walk(json.loads(part.text)):
            if "key" in node:
                name = node["nombre"].lower()
                good = any(w in name for w in ("lasaña 400", "mozzarella", "carne molida"))
                verdicts.append(
                    {"key": node["key"], "verdict": "exact" if good else "reject", "reason": ""}
                )
        return schema.model_validate({"verdicts": verdicts, "retry_queries": []})


def _walk(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, list):
        return [found for child in node for found in _walk(child)]
    if isinstance(node, dict):
        return [node] + [found for child in node.values() for found in _walk(child)]
    return []


def build(tmp_path: Path, demo: str = "true", recipe: Any = RECIPE, **gateway_options: Any):
    gateway = FakeRappiGateway(**gateway_options)
    app = create_app(
        Settings(_env_file=None, demo_mode=demo),  # type: ignore[call-arg]
        gateway=gateway,
        recipe_llm=ScriptedLLM(recipe),
        matching_llm=AcceptingMatcher(),
        tracer=JsonlTracer(tmp_path / "log.jsonl"),
    )
    return TestClient(app, base_url="http://localhost", headers=HEADERS), gateway


def reach_cart(client: TestClient) -> dict[str, Any]:
    assert client.post("/api/recipe", json={"text": "lasaña para 6"}).status_code == 200
    plans = client.post("/api/search").json()["plans"]
    state = client.post("/api/cart", json={"plan_id": plans[0]["id"]})
    assert state.status_code == 200, state.json()
    return state.json()


# ── Camino feliz ────────────────────────────────────────────────────────────
def test_demo_llega_hasta_el_final_sin_llamar_a_place_order(tmp_path: Path) -> None:
    client, gateway = build(tmp_path)
    state = reach_cart(client)
    assert state["receipts"][0]["receipt"]["total"] > 0
    body = {"receipt_hash": state["receipts"][0]["hash"]}
    assert client.post("/api/approve", json=body).json()["state"] == "APPROVED"
    paid = client.post("/api/pay", json=body).json()
    assert paid["state"] == "DEMO_COMPLETE" and paid["receipts"][0]["order"]["simulated"]
    assert gateway.count("place_order") == 0


def test_con_demo_apagada_paga_una_sola_vez(tmp_path: Path) -> None:
    client, gateway = build(tmp_path, demo="false")
    body = {"receipt_hash": reach_cart(client)["receipts"][0]["hash"]}
    client.post("/api/approve", json=body)
    assert client.post("/api/pay", json=body).json()["state"] == "ORDERED"
    assert client.post("/api/pay", json=body).status_code == 409
    assert gateway.count("place_order") == 1


# ── Compra repartida ────────────────────────────────────────────────────────
# La mozzarella está agotada en la primera tienda: se completa en otra.
def test_lo_que_falta_se_compra_en_otra_tienda_y_se_paga_aparte(tmp_path: Path) -> None:
    client, gateway = build(tmp_path, demo="false")
    gateway.out_of_stock.add("1006")
    state = reach_cart(client)
    assert state["plans"][0]["missing"] == [] and len(state["receipts"]) == 2
    first, second = (entry["hash"] for entry in state["receipts"])

    client.post("/api/approve", json={"receipt_hash": first})
    # Aprobar una tienda no permite pagar la otra.
    assert client.post("/api/pay", json={"receipt_hash": second}).status_code == 409
    partial = client.post("/api/pay", json={"receipt_hash": first}).json()
    assert partial["state"] == "CART_READY"
    # Con una tienda pagada no se puede rehacer la compra.
    assert client.post("/api/search").status_code == 409

    client.post("/api/approve", json={"receipt_hash": second})
    assert client.post("/api/pay", json={"receipt_hash": second}).json()["state"] == "ORDERED"
    assert gateway.count("place_order") == 2


# ── Defensas ────────────────────────────────────────────────────────────────
def test_no_se_puede_pagar_sin_aprobar(tmp_path: Path) -> None:
    client, gateway = build(tmp_path, demo="false")
    body = {"receipt_hash": reach_cart(client)["receipts"][0]["hash"]}
    assert client.post("/api/pay", json=body).status_code == 409
    assert gateway.count("place_order") == 0


def test_cambio_de_precio_obliga_a_aprobar_de_nuevo(tmp_path: Path) -> None:
    client, gateway = build(tmp_path, demo="false")
    state = reach_cart(client)
    body = {"receipt_hash": state["receipts"][0]["hash"]}
    client.post("/api/approve", json=body)
    gateway.set_price(state["receipts"][0]["receipt"]["lines"][0]["product_id"], 99999)
    assert client.post("/api/pay", json=body).status_code == 409
    after = client.get("/api/state").json()
    assert (
        after["state"] == "CART_READY"
        and after["receipts"][0]["hash"] != state["receipts"][0]["hash"]
    )
    assert gateway.count("place_order") == 0


def test_marcar_lo_que_ya_tengo_evita_buscarlo(tmp_path: Path) -> None:
    client, gateway = build(tmp_path)
    recipe = client.post("/api/recipe", json={"text": "lasaña"}).json()["recipe"]
    first = recipe["ingredients"][0]["id"]
    client.put("/api/recipe/ingredients", json={"owned_ids": [first]})
    plans = client.post("/api/search").json()["plans"]
    assert all(m["ingredient_id"] != first for p in plans for q in p["parts"] for m in q["matches"])


def test_avisa_alergias(tmp_path: Path) -> None:
    client, _ = build(tmp_path, preferences={"allergies": ["maní"]})
    assert any("maní" in w for w in reach_cart(client)["warnings"])


def test_avisa_cuando_el_total_supera_el_presupuesto(tmp_path: Path) -> None:
    client, _ = build(tmp_path, recipe=RECIPE | {"budget": 1000})
    state = reach_cart(client)
    assert state["recipe"]["budget"] == 1000
    assert any("presupuesto" in w for w in state["warnings"])


def test_si_supera_el_presupuesto_hay_que_aceptarlo_para_aprobar(tmp_path: Path) -> None:
    client, _ = build(tmp_path, recipe=RECIPE | {"budget": 1000})
    state = reach_cart(client)
    assert "no alcanza" in state["budget_notice"] and state["over_budget"] > 0
    body = {"receipt_hash": state["receipts"][0]["hash"]}
    assert client.post("/api/approve", json=body).status_code == 409
    accepted = client.post("/api/approve", json=body | {"accept_over_budget": True})
    assert accepted.json()["state"] == "APPROVED"


def test_empezar_de_nuevo_borra_la_compra_y_la_aprobacion(tmp_path: Path) -> None:
    client, _ = build(tmp_path)
    old = reach_cart(client)["receipts"][0]["hash"]
    client.post("/api/approve", json={"receipt_hash": old})
    state = client.post("/api/reset").json()
    assert state["state"] == "NEW" and not state["recipe"]
    assert not state["plans"] and not state["receipts"]
    assert client.post("/api/pay", json={"receipt_hash": old}).status_code == 409


def test_la_busqueda_tiene_un_tiempo_maximo(tmp_path: Path, monkeypatch: Any) -> None:
    client, gateway = build(tmp_path)

    async def never(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(5)

    monkeypatch.setattr(gateway, "search_market", never)
    monkeypatch.setattr("app.orchestrator.flow.SEARCH_DEADLINE_SECONDS", 0.05)
    client.post("/api/recipe", json={"text": "lasaña"})
    response = client.post("/api/search")
    assert response.status_code == 409 and "tardó demasiado" in response.json()["error"]
    assert client.get("/api/state").json()["state"] == "RECIPE_READY"


def test_falla_del_modelo_deja_la_sesion_viva(tmp_path: Path) -> None:
    client, _ = build(tmp_path, recipe=LLMUnavailable("caído"))
    assert client.post("/api/recipe", json={"text": "lasaña"}).status_code == 503
    assert client.get("/api/state").json()["state"] == "NEW"


def test_rechaza_peticiones_de_otro_sitio(tmp_path: Path) -> None:
    client, _ = build(tmp_path)
    forged = client.post("/api/search", headers={"X-Requested-With": ""})
    assert forged.status_code == 403
    assert client.get("/health", headers={"host": "malo.example"}).status_code == 400


def test_sirve_la_pantalla_y_las_trazas_no_llevan_datos(tmp_path: Path) -> None:
    client, _ = build(tmp_path)
    page = client.get("/")
    assert "De receta a mercado" in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]
    tracer = JsonlTracer(tmp_path / "t.jsonl")
    tracer.record("rappi", "x", 1.0, True, address="Calle falsa", count=1)
    assert "Calle falsa" not in (tmp_path / "t.jsonl").read_text(encoding="utf-8")
