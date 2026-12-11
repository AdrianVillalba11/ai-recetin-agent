"""Defensas del control de pago que el mutation testing encontró sin prueba (spec 06)."""

import pytest

from app.checkout.guard import CheckoutGuard, PaymentOutcomeUnknown
from app.checkout.store_names import same_store
from app.domain.errors import ApprovalInvalid, RappiUnavailable
from tests.checkout.test_guard import Clock, StubGateway, line, receipt


def new_guard(gateway: StubGateway) -> CheckoutGuard:
    return CheckoutGuard(gateway, demo_mode=False, clock=Clock())


# ── Cada rechazo dice por qué ───────────────────────────────────────────────
# El mensaje es lo que ve la persona: sin él no sabe qué hacer.
@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"lines": ()}, "carrito está vacío"),
        ({"total": 0}, "es cero"),
        (
            {"lines": (line("p1", in_stock=False), line("p2", in_stock=False))},
            "Producto p1, Producto p2",
        ),
    ],
)
def test_un_recibo_que_no_se_puede_pagar_dice_por_que(changes: dict, message: str) -> None:
    with pytest.raises(ApprovalInvalid, match=message):
        new_guard(StubGateway()).approve(receipt(**changes))


def test_un_total_de_un_peso_si_se_puede_aprobar() -> None:
    assert new_guard(StubGateway()).approve(receipt(total=1))


async def test_pagar_sin_aprobacion_lo_dice() -> None:
    with pytest.raises(ApprovalInvalid, match="No hay una aprobación vigente"):
        await new_guard(StubGateway()).pay("otro")


async def test_si_se_anula_mientras_consulta_lo_dice_y_no_paga() -> None:
    gateway = StubGateway()
    guard = new_guard(gateway)
    approved = guard.approve(gateway.cart)
    gateway.on_orders = guard.invalidate
    with pytest.raises(ApprovalInvalid, match="No hay una aprobación vigente"):
        await guard.pay(approved.receipt_hash)
    assert gateway.place_calls == []


@pytest.mark.parametrize(
    ("failing", "message"),
    [("view_error", "consultar el carrito"), ("orders_error", "pedidos activos")],
)
async def test_si_una_consulta_falla_dice_cual(failing: str, message: str) -> None:
    gateway = StubGateway()
    guard = new_guard(gateway)
    approved = guard.approve(gateway.cart)
    setattr(gateway, failing, RuntimeError("caída"))
    with pytest.raises(RappiUnavailable, match=message):
        await guard.pay(approved.receipt_hash)
    assert gateway.place_calls == []


async def test_un_cobro_dudoso_conserva_la_causa() -> None:
    gateway = StubGateway()
    guard = new_guard(gateway)
    approved = guard.approve(gateway.cart)
    gateway.place_error = TimeoutError("sin respuesta")
    with pytest.raises(PaymentOutcomeUnknown) as caught:
        await guard.pay(approved.receipt_hash)
    assert caught.value.__cause__ is gateway.place_error


# ── La misma tienda escrita junta o separada ────────────────────────────────
@pytest.mark.parametrize(("first", "second"), [("Su Rico", "SuRico"), ("SuRico", "Su Rico")])
def test_reconoce_la_tienda_escrita_sin_espacios(first: str, second: str) -> None:
    assert same_store(first, second)
