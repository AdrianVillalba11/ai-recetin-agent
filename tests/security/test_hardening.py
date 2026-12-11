"""Defensas ante entradas y respuestas del modelo manipuladas (spec 08)."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.domain.errors import LLMInvalidOutput
from app.domain.models import Ingredient, MatchKind, Product, Unit
from app.llm.scripted import ScriptedLLM
from app.main import create_app
from app.matching.matcher import MAX_UNITS, Matcher
from app.observability.tracer import JsonlTracer
from app.rappi.fake import FakeRappiGateway
from app.recipes.interpreter import RecipeInterpreter


def draft(quantity: float, name: str = "Arroz") -> dict[str, Any]:
    item = {"name": name, "quantity": quantity, "unit": "unit", "search_query": name}
    return {
        "kind": "recipe",
        "question": None,
        "title": "T" * 500,
        "servings": 2,
        "ingredients": [item | {"optional": False}],
    }


async def test_una_cantidad_absurda_del_modelo_se_rechaza() -> None:
    llm = ScriptedLLM(draft(500_000))
    with pytest.raises(LLMInvalidOutput):
        await RecipeInterpreter(llm).interpret("500000 botellas")


async def test_los_textos_del_modelo_se_recortan() -> None:
    recipe = await RecipeInterpreter(ScriptedLLM(draft(1, "x" * 5000))).interpret("arroz")
    assert len(recipe.title) <= 120  # type: ignore[union-attr]
    assert len(recipe.ingredients[0].search_query) <= 80  # type: ignore[union-attr]


def test_nunca_se_piden_mas_de_treinta_paquetes() -> None:
    ingredient = Ingredient(id="i", name="n", quantity=20_000, unit=Unit.GRAM, search_query="n")
    product = Product(product_id="p", name="n 1 g", price=100, presentation="1 g")
    _, match = Matcher._option(ingredient, product, (MatchKind.EXACT, ""))
    assert match.units == MAX_UNITS and match.needs_review


def test_rechaza_peticiones_demasiado_grandes(tmp_path: Path) -> None:
    app = create_app(
        Settings(_env_file=None),  # type: ignore[call-arg]
        gateway=FakeRappiGateway(),
        recipe_llm=ScriptedLLM(),
        matching_llm=ScriptedLLM(),
        tracer=JsonlTracer(tmp_path / "log.jsonl"),
    )
    client = TestClient(app, base_url="http://localhost", headers={"X-Requested-With": "receta"})
    response = client.post("/api/recipe", content=b"x" * 8_000_001)
    assert response.status_code == 413
