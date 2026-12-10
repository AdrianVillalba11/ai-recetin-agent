"""Pruebas de los contratos compartidos (aceptación de la spec 01)."""

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.domain.models import Ingredient, Product, Unit

DOMAIN = Path(__file__).resolve().parents[2] / "app" / "domain"


# ── Los datos inválidos no entran ───────────────────────────────────────────
def test_rechaza_precio_negativo() -> None:
    with pytest.raises(ValidationError):
        Product(product_id="1", name="Queso", price=-1)


@pytest.mark.parametrize("quantity", [0, -5])
def test_rechaza_cantidad_no_positiva(quantity: int) -> None:
    with pytest.raises(ValidationError):
        Ingredient(id="a", name="Carne", quantity=quantity, unit=Unit.GRAM, search_query="carne")


def test_rechaza_unidad_desconocida() -> None:
    with pytest.raises(ValidationError):
        Ingredient.model_validate(
            {"id": "a", "name": "Leche", "quantity": 1, "unit": "taza", "search_query": "leche"}
        )


# ── El dominio no depende de infraestructura ────────────────────────────────
def test_dominio_no_importa_red_disco_ni_frameworks() -> None:
    allowed = {"app", "collections", "datetime", "enum", "pydantic", "typing"}
    for file in DOMAIN.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] in allowed, f"{file.name} importa {name}"
