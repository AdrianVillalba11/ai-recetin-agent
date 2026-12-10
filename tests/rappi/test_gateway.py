"""Pruebas del gateway MCP (spec 02): traducción, errores, reintentos y límites.

No hay red: el gateway recibe una función de llamada que se guiona en cada prueba.
"""

import asyncio
from typing import Any

import pytest

from app.domain.errors import PaymentError, RappiAuthRequired, RappiUnavailable
from app.domain.models import Address, CartLine, StoreResult
from app.rappi.gateway import ALLOWED_TOOLS, McpRappiGateway


# ── Doble de la llamada a tools ─────────────────────────────────────────────
# Cada tool tiene una cola de respuestas; la última se repite.
class Caller:
    def __init__(self, **scripts: Any) -> None:
        self.scripts = {
            name: value if isinstance(value, list) else [value] for name, value in scripts.items()
        }
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, arguments))
        queue = self.scripts[name]
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(response, BaseException):
            raise response
        if callable(response):
            return await response()
        return response

    def count(self, name: str) -> int:
        return sum(1 for called, _ in self.calls if called == name)


class Sleeps(list[float]):
    async def __call__(self, seconds: float) -> None:
        self.append(seconds)


def gateway(caller: Caller, **options: Any) -> McpRappiGateway:
    options.setdefault("sleep", Sleeps())
    return McpRappiGateway(caller, **options)


async def hang() -> dict[str, Any]:
    await asyncio.sleep(60)
    return {}


# ── Respuestas con la forma observada ───────────────────────────────────────
ADDRESSES = {
    "status": "success",
    "active_address": {"id": 7, "address": "Calle de ejemplo", "lat": 4.6, "lng": -74.0, "tag": ""},
    "addresses": [],
}
ADDRESS = Address(id=7, label="Casa", lat=4.6, lng=-74.0)
SEARCH = {
    "status": "success",
    "stores": [
        {
            "store_name": "Tienda A",
            "store_id": 900,
            "store_type": "hiper",
            "delivery_now": True,
            "products": [
                {
                    "id": "900_11",
                    "product_id": 11,
                    "name": "Mozzarella 400 g",
                    "price": 12500.0,
                    "presentation": "400 g",
                    "sale_type": "U",
                    "in_stock": True,
                    "extra": "se ignora",
                }
            ],
        }
    ],
}
STORE = StoreResult(store_id=900, store_type="hiper", name="Tienda A")


def money(amount: float) -> dict[str, float]:
    return {"amount": amount}


def cart(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "store_type": "hiper",
        "cart_totals": {
            "total": "30900.0",
            "sub_values": [
                {"type": "product_total", "raw_value": "25000.0"},
                {"type": "shipping", "raw_value": "3900.0"},
                {"type": "service_fee", "raw_value": "2000.0"},
            ],
        },
        "products_summary": [
            {
                "product_id": 11,
                "name": "Mozzarella 400 g",
                "price": 12500.0,
                "units": 2,
                "in_stock": True,
                "line_total_money": money(25000),
            }
        ],
        "store": {"id": 900, "name": "Tienda A", "eta": "30-40 min"},
        "delivery_address": {"id": 7},
        "payment_method": {"payment_label": "Tarjeta de ejemplo"},
        "subtotal_money": money(25000),
        "delivery_money": money(3900),
        "service_fee_money": money(2000),
        "tip_money": money(0),
        "total_money": money(30900),
    }
    data.update(changes)
    return {"status": "success", "cart_data": data}


# ── Traducción a los modelos ────────────────────────────────────────────────
async def test_direccion_activa() -> None:
    address = await gateway(Caller(get_user_addresses=ADDRESSES)).active_address()
    assert address == Address(id=7, label="Calle de ejemplo", lat=4.6, lng=-74.0)


async def test_preferencias() -> None:
    caller = Caller(get_user_preferences={"status": "success", "data": {"allergy": ["maní"]}})
    assert await gateway(caller).preferences() == {"allergy": ["maní"]}


async def test_busqueda_envia_argumentos_y_traduce() -> None:
    caller = Caller(search_stores_products_available=SEARCH)
    stores = await gateway(caller).search_market("mozzarella", ADDRESS, store_id=900)
    arguments = caller.calls[0][1]
    assert arguments == {
        "lat": 4.6,
        "lng": -74.0,
        "query": "mozzarella",
        "vertical": "market",
        "store_id": 900,
        "max_stores": 5,
        "max_products": 10,
    }
    product = stores[0].products[0]
    assert (stores[0].store_type, product.product_id, product.price) == ("hiper", "11", 12500)


async def test_busqueda_sin_resultados() -> None:
    caller = Caller(search_stores_products_available={"status": "no_results", "stores": []})
    assert await gateway(caller).search_market("x", ADDRESS) == []
    assert "store_id" not in caller.calls[0][1]


async def test_crear_carrito() -> None:
    caller = Caller(create_shopping_cart={"status": "success", "message": "ok"})
    await gateway(caller).create_cart(STORE, [CartLine(product_id="11", units=2)], 7)
    assert caller.calls[0][1] == {
        "store_id": 900,
        "store_type": "hiper",
        "address_id": 7,
        "products": [{"id": "11", "units": 2, "toppings": []}],
    }


async def test_ver_carrito() -> None:
    receipt = await gateway(Caller(view_cart=cart())).view_cart("hiper")
    assert (receipt.store_id, receipt.address_id, receipt.eta_minutes) == (900, 7, 40)
    assert (receipt.subtotal, receipt.delivery, receipt.service_fee, receipt.total) == (
        25000,
        3900,
        2000,
        30900,
    )
    assert receipt.discount == 0 and receipt.payment_label == "Tarjeta de ejemplo"
    assert receipt.lines[0].line_total == 25000 and receipt.lines[0].units == 2


async def test_ver_carrito_usa_sub_values_si_faltan_los_campos() -> None:
    response = cart()
    for key in ("subtotal_money", "delivery_money", "service_fee_money", "total_money"):
        del response["cart_data"][key]
    response["cart_data"]["discount_money"] = money(-1000)
    receipt = await gateway(Caller(view_cart=response)).view_cart("hiper")
    assert (receipt.subtotal, receipt.delivery, receipt.service_fee) == (25000, 3900, 2000)
    assert (receipt.total, receipt.discount) == (30900, 1000)


async def test_pedidos_activos() -> None:
    caller = Caller(
        get_active_orders={
            "status": "success",
            "active_orders": [{"id": "55", "state": "in_progress", "store_name": "Tienda A"}],
        }
    )
    orders = await gateway(caller).active_orders()
    assert (orders[0].order_id, orders[0].store_name) == (55, "Tienda A")


# ── Formas inesperadas: siempre RappiUnavailable ────────────────────────────
BAD_SHAPES: list[tuple[str, str, Any]] = [
    ("active_address", "get_user_addresses", {"status": "success"}),
    ("active_address", "get_user_addresses", {"status": "error"}),
    ("preferences", "get_user_preferences", {"status": "success", "data": {"a": "texto"}}),
    ("search", "search_stores_products_available", {"status": "success", "stores": "x"}),
    (
        "search",
        "search_stores_products_available",
        {"status": "success", "stores": [{"store_id": 1, "products": []}]},
    ),
    ("view_cart", "view_cart", cart(store={})),
    ("view_cart", "view_cart", cart(total_money=money(-5))),
    ("view_cart", "view_cart", cart(delivery_address=None)),
    ("view_cart", "view_cart", cart(store_type="otro")),
    ("view_cart", "view_cart", cart(products_summary=[{"name": "sin id"}])),
    ("active_orders", "get_active_orders", {"status": "success", "active_orders": [{}]}),
    ("active_orders", "get_active_orders", "texto suelto"),
    ("place_order", "place_order", {"cualquier": "cosa"}),
    ("place_order", "place_order", {"status": "error", "error_code": "codigo_nuevo"}),
]


@pytest.mark.parametrize(("method", "tool", "response"), BAD_SHAPES)
async def test_forma_inesperada(method: str, tool: str, response: Any) -> None:
    caller = Caller(**{tool: response})
    target = gateway(caller)
    calls = {
        "active_address": lambda: target.active_address(),
        "preferences": lambda: target.preferences(),
        "search": lambda: target.search_market("x", ADDRESS),
        "view_cart": lambda: target.view_cart("hiper"),
        "active_orders": lambda: target.active_orders(),
        "place_order": lambda: target.place_order("hiper"),
    }
    with pytest.raises(RappiUnavailable):
        await calls[method]()
    # Una respuesta mal formada no se reintenta.
    assert caller.count(tool) == 1


# ── Autenticación, tiempo y reintentos ──────────────────────────────────────
async def test_sin_sesion_no_se_reintenta() -> None:
    caller = Caller(get_active_orders=RappiAuthRequired())
    with pytest.raises(RappiAuthRequired):
        await gateway(caller).active_orders()
    assert caller.count("get_active_orders") == 1


async def test_lectura_reintenta_dos_veces_con_espera_creciente() -> None:
    sleeps = Sleeps()
    caller = Caller(get_user_addresses=[ConnectionError(), RappiUnavailable(), ADDRESSES])
    await gateway(caller, sleep=sleeps).active_address()
    assert caller.count("get_user_addresses") == 3
    assert len(sleeps) == 2 and sleeps[1] > sleeps[0] > 0


async def test_lectura_se_rinde_tras_tres_intentos() -> None:
    caller = Caller(get_user_addresses=RuntimeError("secreto"))
    with pytest.raises(RappiUnavailable) as error:
        await gateway(caller).active_address()
    assert caller.count("get_user_addresses") == 3
    assert "secreto" not in str(error.value)


async def test_tiempo_agotado() -> None:
    caller = Caller(get_user_addresses=hang)
    with pytest.raises(RappiUnavailable):
        await gateway(caller, timeout=0.01).active_address()


def test_tiempo_maximo_por_defecto() -> None:
    assert McpRappiGateway(Caller()).timeout == 15


@pytest.mark.parametrize("failure", [RappiUnavailable(), ConnectionError(), hang])
async def test_place_order_nunca_se_reintenta(failure: Any) -> None:
    caller = Caller(place_order=failure)
    with pytest.raises(RappiUnavailable):
        await gateway(caller, timeout=0.01).place_order("hiper")
    assert caller.count("place_order") == 1


async def test_crear_carrito_no_se_reintenta() -> None:
    caller = Caller(create_shopping_cart=ConnectionError())
    with pytest.raises(RappiUnavailable):
        await gateway(caller).create_cart(STORE, [CartLine(product_id="11", units=1)], 7)
    assert caller.count("create_shopping_cart") == 1


# ── Lista permitida ─────────────────────────────────────────────────────────
def test_tools_prohibidas_fuera_de_la_lista() -> None:
    for name in ("set_payment_method", "add_coupon", "set_cart_tip", "set_country"):
        assert name not in ALLOWED_TOOLS


async def test_tool_no_permitida_se_rechaza_sin_llamar() -> None:
    caller = Caller(add_coupon={})
    with pytest.raises(RappiUnavailable):
        await gateway(caller)._read("add_coupon", {})
    assert caller.calls == []


# ── Pago ────────────────────────────────────────────────────────────────────
async def test_pedido_exitoso() -> None:
    caller = Caller(place_order={"status": "success", "order_id": 123, "message": "listo"})
    result = await gateway(caller).place_order("hiper")
    assert caller.calls == [("place_order", {"confirm": True, "store_type": "hiper"})]
    assert (result.order_id, result.simulated, result.message) == (123, False, "listo")


async def test_deuda_con_enlace_en_la_respuesta() -> None:
    caller = Caller(
        place_order={
            "status": "error",
            "error_code": "user_has_debt",
            "debt": {"total": 8000.0},
            "pay_debt_url": "https://pagos.example/deuda",
        }
    )
    with pytest.raises(PaymentError) as error:
        await gateway(caller).place_order("hiper")
    assert (error.value.code, error.value.url, error.value.amount) == (
        "user_has_debt",
        "https://pagos.example/deuda",
        8000,
    )
    assert len(caller.calls) == 1


async def test_deuda_sin_enlace_se_pide_aparte() -> None:
    caller = Caller(
        place_order={"status": "error", "error_code": "user_has_debt"},
        get_pay_debt_link={
            "status": "success",
            "pay_debt_url": "https://pagos.example/d",
            "debt": {"total": 500},
        },
    )
    with pytest.raises(PaymentError) as error:
        await gateway(caller).place_order("hiper")
    assert (error.value.url, error.value.amount) == ("https://pagos.example/d", 500)
    assert caller.count("place_order") == 1


@pytest.mark.parametrize(
    "code",
    [
        "payment_method_not_chargeable",
        "payment_method_unconfirmed",
        "payment_method_challenge_required",
    ],
)
async def test_errores_de_pago_piden_enlace_manual(code: str) -> None:
    caller = Caller(
        place_order={"status": "error", "error_code": code},
        get_manual_checkout_link={"status": "success", "url": "https://pagos.example/manual"},
    )
    with pytest.raises(PaymentError) as error:
        await gateway(caller).place_order("hiper")
    assert (error.value.code, error.value.url) == (code, "https://pagos.example/manual")
    assert caller.count("place_order") == 1


@pytest.mark.parametrize(
    "link", [ConnectionError(), RappiAuthRequired(), {"status": "success", "url": "javascript:x"}]
)
async def test_error_de_pago_sobrevive_si_falla_el_enlace(link: Any) -> None:
    caller = Caller(
        place_order={"status": "error", "error_code": "payment_method_unconfirmed"},
        get_manual_checkout_link=link,
    )
    with pytest.raises(PaymentError) as error:
        await gateway(caller).place_order("hiper")
    assert error.value.url is None
