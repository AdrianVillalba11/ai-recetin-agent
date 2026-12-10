"""El gateway entiende una respuesta de `view_cart` observada en Rappi real (anonimizada)."""

from typing import Any

import pytest

from app.domain.errors import RappiUnavailable
from app.rappi.gateway import McpRappiGateway


# ── Respuesta observada ─────────────────────────────────────────────────────
# Misma forma que devuelve Rappi; dirección y tarjeta son inventadas.
def money(amount: int) -> dict[str, Any]:
    return {"amount": amount, "currency": "COP"}


def item(product_id: str, name: str, price: int, units: int) -> dict[str, Any]:
    return {
        "id": f"1_{product_id}",
        "product_id": product_id,
        "name": name,
        "price": price,
        "units": units,
        "in_stock": True,
        "line_total_money": money(price * units),
    }


FULL_CART: dict[str, Any] = {
    "status": "success",
    "cart_data": {
        "store_type": "hiper",
        "cart_totals": {
            "sub_values": [
                {"type": "product_total", "raw_value": "66200.0"},
                {"type": "shipping", "raw_value": "0.0"},
                {"type": "service_fee", "raw_value": "674.0"},
            ],
            "total": 66874,
        },
        "products_summary": [
            item("1506980", "Pasta para lasaña 400 g", 10900, 1),
            item("189621", "Queso mozzarella x250g", 14000, 2),
            item("2121373324", "Carne molida 80/20", 13650, 2),
        ],
        "store": {"id": 6660091, "name": "Éxito, Sede de prueba", "eta": 29},
        "delivery_address": {"id": 1},
        "payment_method": {"payment_label": "Visa •• 0000"},
        "subtotal_money": money(66200),
        "delivery_money": money(0),
        "service_fee_money": money(674),
        "tip_money": money(0),
        "total_money": money(66874),
        "discount_money": money(3650),
    },
}

EMPTY_CART: dict[str, Any] = {
    "status": "success",
    "message": "Shopping cart is empty",
    "cart_data": {
        "store_type": "hiper",
        "cart_totals": {"sub_values": [], "total": 0},
        "products_summary": [],
        "store": {},
        "delivery_address": {"id": 1},
        "total_money": money(0),
    },
}


def gateway(response: dict[str, Any]) -> McpRappiGateway:
    async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return response

    return McpRappiGateway(call)


# ── Pruebas ─────────────────────────────────────────────────────────────────
async def test_lee_el_recibo_completo() -> None:
    receipt = await gateway(FULL_CART).view_cart("hiper")
    assert (receipt.subtotal, receipt.delivery, receipt.service_fee) == (66200, 0, 674)
    assert (receipt.total, receipt.discount, receipt.eta_minutes) == (66874, 3650, 29)
    assert [line.units for line in receipt.lines] == [1, 2, 2]


async def test_carrito_vacio_nunca_produce_un_recibo() -> None:
    with pytest.raises(RappiUnavailable):
        await gateway(EMPTY_CART).view_cart("hiper")
