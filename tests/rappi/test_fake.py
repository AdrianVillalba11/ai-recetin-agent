"""Pruebas del gateway falso: es el que usan el resto de módulos y la demo."""

import pytest

from app.domain.errors import PaymentError, RappiAuthRequired, RappiUnavailable
from app.domain.models import CartLine, StoreResult
from app.domain.ports import RappiGateway
from app.rappi.fake import FakeRappiGateway


async def fill_cart(fake: RappiGateway) -> StoreResult:
    address = await fake.active_address()
    store = (await fake.search_market("mozzarella", address))[0]
    line = CartLine(product_id=store.products[0].product_id, units=2)
    await fake.create_cart(store, [line], address.id)
    return store


# ── Escenario de lasaña ─────────────────────────────────────────────────────
async def test_hay_varias_tiendas_y_ruido() -> None:
    fake = FakeRappiGateway()
    address = await fake.active_address()
    stores = await fake.search_market("queso mozzarella", address)
    assert 2 <= len(stores) <= 3
    names = [p.name.lower() for s in stores for p in s.products]
    assert any("mozzarella" in n for n in names)
    assert any("mozzarella" not in n for n in names)  # resultado que no corresponde


@pytest.mark.parametrize(
    "query",
    ["pasta para lasaña", "carne molida", "salsa de tomate", "queso parmesano", "cebolla", "leche"],
)
async def test_ingredientes_de_lasana(query: str) -> None:
    fake = FakeRappiGateway()
    assert await fake.search_market(query, await fake.active_address())


async def test_filtro_por_tienda_y_sin_resultados() -> None:
    fake = FakeRappiGateway()
    address = await fake.active_address()
    first = (await fake.search_market("leche", address))[0]
    only = await fake.search_market("leche", address, store_id=first.store_id)
    assert [s.store_id for s in only] == [first.store_id]
    assert await fake.search_market("destornillador", address) == []


async def test_recibo_cuadra() -> None:
    fake = FakeRappiGateway()
    store = await fill_cart(fake)
    receipt = await fake.view_cart(store.store_type)
    assert receipt.subtotal == sum(line.line_total for line in receipt.lines)
    assert receipt.total == (
        receipt.subtotal + receipt.delivery + receipt.service_fee + receipt.tip - receipt.discount
    )


async def test_carrito_vacio_o_tipo_equivocado() -> None:
    fake = FakeRappiGateway()
    with pytest.raises(RappiUnavailable):
        await fake.view_cart("hiper")


async def test_cambio_de_precio_cambia_el_total() -> None:
    fake = FakeRappiGateway()
    store = await fill_cart(fake)
    before = await fake.view_cart(store.store_type)
    fake.set_price(before.lines[0].product_id, before.lines[0].unit_price + 1000)
    assert (await fake.view_cart(store.store_type)).total == before.total + 2000


# ── Fallas simuladas ────────────────────────────────────────────────────────
@pytest.mark.parametrize("error", [RappiUnavailable(), RappiAuthRequired()])
async def test_falla_una_vez(error: Exception) -> None:
    fake = FakeRappiGateway()
    fake.fail("active_address", error)
    with pytest.raises(type(error)):
        await fake.active_address()
    assert await fake.active_address()


async def test_falla_siempre() -> None:
    fake = FakeRappiGateway()
    fake.fail("preferences", RappiUnavailable(), times=None)
    for _ in range(3):
        with pytest.raises(RappiUnavailable):
            await fake.preferences()


def test_metodo_desconocido() -> None:
    with pytest.raises(ValueError):
        FakeRappiGateway().fail("no_existe", RappiUnavailable())


async def test_error_de_pago_y_conteo_de_llamadas() -> None:
    fake = FakeRappiGateway()
    store = await fill_cart(fake)
    fake.fail("place_order", PaymentError("user_has_debt", "https://pagos.example/d", 8000))
    with pytest.raises(PaymentError):
        await fake.place_order(store.store_type)
    assert fake.count("place_order") == 1
    assert await fake.active_orders() == []


async def test_pedido_deja_orden_activa() -> None:
    fake = FakeRappiGateway()
    store = await fill_cart(fake)
    result = await fake.place_order(store.store_type)
    orders = await fake.active_orders()
    assert orders[0].order_id == result.order_id and orders[0].store_name == store.name


async def test_resultado_desconocido_con_pedido_creado() -> None:
    fake = FakeRappiGateway()
    store = await fill_cart(fake)
    fake.fail("place_order", RappiUnavailable(), after_effect=True)
    with pytest.raises(RappiUnavailable):
        await fake.place_order(store.store_type)
    assert len(await fake.active_orders()) == 1
