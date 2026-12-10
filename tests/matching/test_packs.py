"""Pruebas de la calculadora de paquetes (spec 04): lectura de presentaciones y unidades."""

import pytest

from app.domain.models import Unit
from app.matching.packs import package_content, parse_presentation, units_needed


# ── Formatos observados en Rappi y variantes cercanas ───────────────────────
# Se prueban por tabla porque cada fila es un texto que puede llegar de verdad.
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("400 g", (400, Unit.GRAM)),
        ("1 x 500 g", (500, Unit.GRAM)),
        ("Refrigerada x 450 g", (450, Unit.GRAM)),
        ("1 Kg", (1000, Unit.GRAM)),
        ("185g", (185, Unit.GRAM)),
        ("1 Und", (1, Unit.UNIT)),
        ("Desde 500g", (500, Unit.GRAM)),
        ("Aprox. 710g/pqt", (710, Unit.GRAM)),
        ("400 gr", (400, Unit.GRAM)),
        ("Lasagna DORIA Precocida x 400 gramos", (400, Unit.GRAM)),
        ("6 x 200 ml", (1200, Unit.MILLILITER)),
        ("3 und x 80 g", (240, Unit.GRAM)),
        ("1,5 L", (1500, Unit.MILLILITER)),
        ("1.5 kg", (1500, Unit.GRAM)),
        ("1.000 g", (1000, Unit.GRAM)),
        ("900 cc", (900, Unit.MILLILITER)),
        ("1 Litro", (1000, Unit.MILLILITER)),
        ("1 lb", (500, Unit.GRAM)),
        ("2 Libras", (1000, Unit.GRAM)),
        ("1/2 lb", (250, Unit.GRAM)),
        ("Huevos AA x 30 und", (30, Unit.UNIT)),
        ("12 Unidades", (12, Unit.UNIT)),
        ("4 und 500 g", (500, Unit.GRAM)),  # el peso informa más que el conteo
    ],
)
def test_lee_presentaciones(text: str, expected: tuple[float, Unit]) -> None:
    assert parse_presentation(text) == expected


# ── Lo ilegible no se adivina ───────────────────────────────────────────────
@pytest.mark.parametrize(
    "text",
    [None, "", "Bolsa", "Refrigerada", "0 g", "1/0 kg", "1.2.3 kg", "2 grandes", "Leche 100%"],
)
def test_no_inventa_cantidades(text: str | None) -> None:
    assert parse_presentation(text) is None


# ── Presentación ausente o genérica: se mira el nombre ──────────────────────
@pytest.mark.parametrize(
    ("presentation", "name", "expected"),
    [
        (None, "Lasagna DORIA Precocida x 400 gramos", (400, Unit.GRAM)),
        ("Bolsa", "Arroz 500 g", (500, Unit.GRAM)),
        ("1 Und", "Pasta lasaña 400 g", (400, Unit.GRAM)),  # un paquete de 400 g
        ("1 Und", "Aguacate Hass", (1, Unit.UNIT)),
        ("6 Und", "Yogur 150 g", (6, Unit.UNIT)),  # no se sabe si 150 g es por vaso
        ("250 g", "Queso 400 g", (250, Unit.GRAM)),  # manda la presentación
        (None, "Cebolla", None),
    ],
)
def test_contenido_del_paquete(
    presentation: str | None, name: str, expected: tuple[float, Unit] | None
) -> None:
    assert package_content(presentation, name) == expected


# ── A4: se redondea hacia arriba ────────────────────────────────────────────
@pytest.mark.parametrize(
    ("required", "content", "expected"),
    [(700, 450, 2), (450, 450, 1), (451, 450, 2), (10, 450, 1), (0.1 + 0.2, 0.1, 3)],
)
def test_unidades_necesarias(required: float, content: float, expected: int) -> None:
    assert units_needed(required, content) == expected
