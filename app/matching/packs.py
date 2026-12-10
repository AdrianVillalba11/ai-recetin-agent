"""Calculadora de paquetes (spec 04): funciones puras, sin modelo ni red."""

import math
import re

from app.domain.models import Unit

# ── Unidades reconocidas ────────────────────────────────────────────────────
# Cada texto se lleva a la unidad base del dominio con su factor. La libra es la
# colombiana (500 g), porque el mercado probado es Colombia.
_UNITS: dict[str, tuple[Unit, int]] = {
    **dict.fromkeys(("g", "gr", "grs", "gramo", "gramos"), (Unit.GRAM, 1)),
    **dict.fromkeys(("kg", "kgs", "kilo", "kilos", "kilogramo", "kilogramos"), (Unit.GRAM, 1000)),
    **dict.fromkeys(("lb", "lbs", "libra", "libras"), (Unit.GRAM, 500)),
    **dict.fromkeys(("ml", "cc", "cm3", "mililitro", "mililitros"), (Unit.MILLILITER, 1)),
    **dict.fromkeys(("l", "lt", "lts", "litro", "litros"), (Unit.MILLILITER, 1000)),
    **dict.fromkeys(("u", "un", "und", "unds", "unid", "unidad", "unidades"), (Unit.UNIT, 1)),
}

# ── Patrón de "cantidad + unidad" ───────────────────────────────────────────
# Admite multiplicador ("6 x 200 ml", "3 und x 80 g"), fracciones ("1/2 lb") y
# exige que la unidad termine ahí, para no leer "gr" dentro de "grandes".
_UNIT_NAMES = "|".join(sorted(_UNITS, key=len, reverse=True))
_PATTERN = re.compile(
    r"(?:(?<![\d.,/])(?P<times>\d+)\s*(?:(?:und|unds|unidades)\s*)?[x×]\s*)?"
    r"(?<![\d.,/])(?P<amount>\d+/\d+|\d+(?:[.,]\d+)*)\s*"
    rf"(?P<unit>{_UNIT_NAMES})(?![a-záéíóúñ0-9])",
    re.IGNORECASE,
)


def _number(text: str, factor: int) -> float | None:
    """Convierte el número escrito; devuelve None si no tiene sentido."""
    # ── Fracción ────────────────────────────────────────────────────────────
    if "/" in text:
        top, bottom = (int(part) for part in text.split("/"))
        return top / bottom if bottom else None

    # ── Separador de miles ──────────────────────────────────────────────────
    # En Colombia "1.000 g" son mil gramos. Solo aplica a las unidades pequeñas:
    # en kilos o litros el punto se toma como decimal ("1.500 L" es litro y medio).
    if factor == 1 and re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
        return float(text.replace(".", ""))

    try:
        return float(text.replace(",", "."))
    except ValueError:  # varios separadores, por ejemplo "1.2.3"
        return None


def parse_presentation(text: str | None) -> tuple[float, Unit] | None:
    """Lee el contenido de un paquete en unidad base, o None si no se entiende."""
    if not text:
        return None

    # ── Recorrer todas las lecturas posibles ────────────────────────────────
    count: tuple[float, Unit] | None = None
    for found in _PATTERN.finditer(text):
        unit, factor = _UNITS[found["unit"].lower()]
        number = _number(found["amount"], factor)
        total = (number or 0) * factor * int(found["times"] or 1)
        if total <= 0:
            continue
        # Un peso o volumen informa más que un conteo ("4 und 500 g").
        if unit is not Unit.UNIT:
            return total, unit
        count = count or (total, unit)
    return count


def package_content(presentation: str | None, name: str) -> tuple[float, Unit] | None:
    """Contenido de un producto: por su presentación y, si no alcanza, por su nombre."""
    content = parse_presentation(presentation)
    if content is None:
        return parse_presentation(name)

    # ── "1 Und" solo dice que es un paquete ─────────────────────────────────
    # El peso de ese único paquete suele venir en el nombre. Con varias unidades
    # no se hace, porque el peso del nombre podría ser el de cada una.
    if content == (1, Unit.UNIT):
        from_name = parse_presentation(name)
        if from_name is not None and from_name[1] is not Unit.UNIT:
            return from_name
    return content


def units_needed(required: float, content: float) -> int:
    """Paquetes enteros que cubren lo requerido; ambos van en la misma unidad."""
    # El margen evita comprar un paquete de más por el redondeo de los decimales.
    return max(1, math.ceil(required / content - 1e-9))
