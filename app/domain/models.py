"""Modelos de datos que comparten todos los módulos (spec 01).

Convenciones:
- El dinero va en pesos enteros (COP), nunca en decimales.
- Las cantidades van en una unidad base: gramos, mililitros o unidades.
- Los modelos son inmutables: para cambiar algo se crea una copia.
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

# ── Tipos reutilizables ─────────────────────────────────────────────────────
# Validan en el borde: un precio negativo o un nombre vacío no entran al sistema.
Money = Annotated[int, Field(ge=0)]
Quantity = Annotated[float, Field(gt=0)]
Text = Annotated[str, Field(min_length=1)]


class Model(BaseModel):
    """Base común: inmutable y sin campos desconocidos."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Unit(StrEnum):
    GRAM = "g"
    MILLILITER = "ml"
    UNIT = "unit"


class MatchKind(StrEnum):
    EXACT = "exact"
    SUBSTITUTE = "substitute"


# ── Receta ──────────────────────────────────────────────────────────────────
class Ingredient(Model):
    id: Text
    name: Text
    quantity: Quantity
    unit: Unit
    search_query: Text  # lo que se busca en Rappi, sin cantidades
    optional: bool = False
    owned: bool = False  # el usuario ya lo tiene: no se busca ni se compra


class Recipe(Model):
    title: Text
    servings: Annotated[int, Field(gt=0, le=100)]
    ingredients: Annotated[tuple[Ingredient, ...], Field(min_length=1, max_length=20)]
    budget: Money | None = None
    servings_assumed: bool = False  # no se indicaron: la pantalla debe decirlo


class Clarification(Model):
    """El texto no alcanza para armar una receta: se hace una sola pregunta."""

    question: Text


# ── Catálogo de Rappi ───────────────────────────────────────────────────────
class Address(Model):
    id: int
    label: str
    lat: float
    lng: float


class Product(Model):
    product_id: Text
    name: Text
    price: Money
    presentation: str | None = None  # por ejemplo "400 g"; a veces no viene
    sale_type: str = "U"  # "U" es por unidad; otros valores son venta por peso
    in_stock: bool = True


class StoreResult(Model):
    store_id: int
    store_type: Text  # el carrito exige el mismo valor, por ejemplo "hiper"
    name: Text
    delivery_now: bool = False
    products: tuple[Product, ...] = ()


# ── Selección de productos y tienda ─────────────────────────────────────────
class Match(Model):
    ingredient_id: Text
    product: Product
    units: Annotated[int, Field(gt=0)]
    kind: MatchKind
    reason: str = ""
    needs_review: bool = False  # cantidad dudosa: el usuario debe mirarla
    # Otros productos ya validados de la misma tienda, para que el usuario cambie.
    alternatives: tuple["Match", ...] = ()


class StoreMatches(Model):
    """Entrada del optimizador: qué se consiguió en cada tienda."""

    store: StoreResult
    matches: tuple[Match, ...]


class StorePlan(Model):
    """Salida del optimizador: una opción de compra en una sola tienda."""

    store: StoreResult
    matches: tuple[Match, ...]
    missing: tuple[str, ...]  # ids de ingredientes sin producto
    estimated_subtotal: Money  # sin envío ni servicio: se conocen con el carrito


class PurchasePlan(Model):
    """Una forma de hacer la compra: en una tienda o repartida entre varias."""

    id: Text  # ids de las tiendas, por ejemplo "101-202"
    parts: tuple[StoreMatches, ...]  # qué se compra en cada tienda
    missing: tuple[str, ...]  # ids que ninguna de esas tiendas tiene
    left_out: tuple[str, ...] = ()  # opcionales que no entraron por presupuesto
    estimated_subtotal: Money
    over_budget: bool = False


# ── Carrito y pago ──────────────────────────────────────────────────────────
class CartLine(Model):
    product_id: Text
    units: Annotated[int, Field(gt=0)]


class ReceiptLine(Model):
    product_id: Text
    name: Text
    units: Annotated[int, Field(gt=0)]
    unit_price: Money
    line_total: Money
    in_stock: bool = True


class Receipt(Model):
    """Lo que el usuario aprueba. Todos los valores vienen de Rappi."""

    store_id: int
    store_type: Text
    store_name: Text
    lines: tuple[ReceiptLine, ...]
    subtotal: Money
    delivery: Money
    service_fee: Money
    tip: Money = 0
    discount: Money = 0
    total: Money
    eta_minutes: int | None = None
    address_id: int
    payment_label: str = ""


class Approval(Model):
    """Permiso de un solo uso para pagar exactamente un recibo."""

    receipt_hash: Text
    created_at: datetime
    expires_at: datetime
    used: bool = False


class ActiveOrder(Model):
    order_id: int
    store_name: str
    state: str


class OrderResult(Model):
    order_id: int | None = None
    simulated: bool = False  # true en modo demo: no se llamó a Rappi
    message: str = ""


# ── Entrada al modelo de lenguaje ───────────────────────────────────────────
class TextPart(Model):
    text: Text


class ImagePart(Model):
    data: bytes
    media_type: Annotated[str, Field(pattern=r"^image/(jpeg|png)$")]


Part = TextPart | ImagePart
