"""Comparación de nombres de tienda para la regla R5.

Los pedidos activos no traen el id de tienda, solo el nombre, y este puede traer
sufijos de sede. Ante la duda se considera que es la misma tienda.
"""

import re
import unicodedata

# ── Palabras que no identifican a una cadena ────────────────────────────────
# Se ignoran para que "Tiendas D1" y "Tiendas Ara" no se confundan.
_GENERIC = frozenset(
    {"almacen", "almacenes", "el", "la", "los", "las", "market", "mercado"}
    | {"super", "supermercado", "supermercados", "tienda", "tiendas"}
)


# ── Normalización ───────────────────────────────────────────────────────────
# Quita la sede (lo que va tras coma, paréntesis, barra o guion separado), las
# tildes, las mayúsculas y las palabras genéricas, para comparar solo la marca.
def _brand_words(name: str) -> list[str]:
    base = re.split(r"[,(|/]|\s[-–]", name, maxsplit=1)[0]
    plain = unicodedata.normalize("NFKD", base).encode("ascii", "ignore").decode()
    return [word for word in re.findall(r"[a-z0-9]+", plain.casefold()) if word not in _GENERIC]


# ── Comparación ─────────────────────────────────────────────────────────────
# Bloquea si no queda nada que comparar, si la primera palabra de marca coincide
# o si un nombre está contenido en el otro (por ejemplo, escrito sin espacios).
def same_store(first: str, second: str) -> bool:
    a, b = _brand_words(first), _brand_words(second)
    if not a or not b:
        return True
    joined_a, joined_b = "".join(a), "".join(b)
    return a[0] == b[0] or joined_a in joined_b or joined_b in joined_a
