"""Pruebas del control de pago (spec 06). Ninguna llama a Rappi: se usa un doble."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.checkout.guard import CheckoutGuard, PaymentOutcomeUnknown
from app.domain.errors import ApprovalInvalid, PaymentError, RappiAuthRequired, RappiUnavailable
from app.domain.models import (
    ActiveOrder,
    Address,
    CartLine,
    OrderResult,
    Receipt,
    ReceiptLine,
    StoreResult,
)

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


# ── Dobles de prueba ────────────────────────────────────────────────────────
# Reloj manual para mover el tiempo sin esperar.
class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


# Recibo base y líneas; cada prueba cambia solo lo que necesita.
def line(product_id: str = "p1", **changes: Any) -> ReceiptLine:
    data: dict[str, Any] = {
        "product_id": product_id,
        "name": f"Producto {product_id}",
        "units": 2,
        "unit_price": 5000,
        "line_total": 10000,
    }
    return ReceiptLine(**(data | changes))


def receipt(**changes: Any) -> Receipt:
    data: dict[str, Any] = {
        "store_id": 91,
        "store_type": "hiper",
        "store_name": "Éxito",
        "lines": (line("p1"), line("p2")),
        "subtotal": 20000,
        "delivery": 3000,
        "service_fee": 1000,
        "total": 24000,
        "address_id": 7,
        "payment_label": "Visa 1111",
    }
    return Receipt(**(data | changes))


def order(store_name: str, order_id: int = 555) -> ActiveOrder:
    return ActiveOrder(order_id=order_id, store_name=store_name, state="created")


# Doble del puerto de Rappi: cuenta llamadas y permite inyectar fallas o pausas.
class StubGateway:
    def __init__(self) -> None:
        self.cart = receipt()
        self.orders: list[ActiveOrder] = []
        self.orders_after: list[ActiveOrder] | None = None  # lo que se ve tras pagar
        self.view_error: BaseException | None = None
        self.orders_error: BaseException | None = None
        self.orders_error_after: BaseException | None = None
        self.place_error: BaseException | None = None
        self.on_view: Any = None
        self.on_orders: Any = None
        self.view_calls: list[str] = []
        self.orders_calls = 0
        self.place_calls: list[str] = []

    async def view_cart(self, store_type: str) -> Receipt:
        self.view_calls.append(store_type)
        await asyncio.sleep(0)
        if self.on_view:
            self.on_view()
        if self.view_error:
            raise self.view_error
        return self.cart

    async def active_orders(self) -> list[ActiveOrder]:
        self.orders_calls += 1
        await asyncio.sleep(0)
        if self.on_orders:
            self.on_orders()
        if self.place_calls:
            if self.orders_error_after:
                raise self.orders_error_after
            if self.orders_after is not None:
                return self.orders_after
        if self.orders_error:
            raise self.orders_error
        return self.orders

    async def place_order(self, store_type: str) -> OrderResult:
        self.place_calls.append(store_type)
        await asyncio.sleep(0)
        if self.place_error:
            raise self.place_error
        return OrderResult(order_id=1000 + len(self.place_calls), message="ok")

    # El resto del puerto no lo usa el control de pago.
    async def active_address(self) -> Address:
        raise AssertionError("no debe usarse")

    async def preferences(self) -> dict[str, list[str]]:
        raise AssertionError("no debe usarse")

    async def search_market(
        self, query: str, address: Address, store_id: int | None = None
    ) -> list[StoreResult]:
        raise AssertionError("no debe usarse")

    async def create_cart(
        self, store: StoreResult, lines: Sequence[CartLine], address_id: int
    ) -> None:
        raise AssertionError("no debe usarse")


@pytest.fixture
def gateway() -> StubGateway:
    return StubGateway()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def guard(gateway: StubGateway, clock: Clock) -> CheckoutGuard:
    return CheckoutGuard(gateway, demo_mode=False, clock=clock)


# Atajo: aprueba el carrito actual del doble y devuelve el hash aprobado.
def approve(guard: CheckoutGuard, gateway: StubGateway) -> str:
    return guard.approve(gateway.cart).receipt_hash


# ── Camino feliz ────────────────────────────────────────────────────────────
async def test_paga_una_vez_el_recibo_aprobado(guard: CheckoutGuard, gateway: StubGateway) -> None:
    result = await guard.pay(approve(guard, gateway))
    assert result.order_id == 1001
    assert not result.simulated
    assert gateway.place_calls == ["hiper"]
    assert gateway.view_calls == ["hiper"]


def test_la_aprobacion_vence_en_cinco_minutos(guard: CheckoutGuard) -> None:
    approval = guard.approve(receipt())
    assert approval.created_at == START
    assert approval.expires_at == START + timedelta(minutes=5)
    assert not approval.used


async def test_reloj_por_defecto(gateway: StubGateway) -> None:
    guard = CheckoutGuard(gateway, demo_mode=False)
    approval = guard.approve(gateway.cart)
    assert approval.created_at.tzinfo is not None
    await guard.pay(approval.receipt_hash)
    assert len(gateway.place_calls) == 1


# ── Hash del recibo ─────────────────────────────────────────────────────────
def test_hash_no_depende_del_orden_de_las_lineas(guard: CheckoutGuard) -> None:
    reordered = receipt(lines=(line("p2"), line("p1")))
    assert guard.receipt_hash(reordered) == guard.receipt_hash(receipt())


@pytest.mark.parametrize(
    "changes",
    [
        {"store_id": 92},
        {"store_type": "express"},
        {"lines": (line("p1"), line("p3"))},
        {"lines": (line("p1"), line("p2", units=3))},
        {"lines": (line("p1"), line("p2", unit_price=5001))},
        {"lines": (line("p1"), line("p2", line_total=10001))},
        {"lines": (line("p1"),)},
        {"lines": (line("p1"), line("p2"), line("p2"))},
        {"total": 24001},
        {"address_id": 8},
        {"payment_label": "Visa 2222"},
    ],
)
def test_hash_cambia_con_cada_dato_aprobado(guard: CheckoutGuard, changes: dict[str, Any]) -> None:
    assert guard.receipt_hash(receipt(**changes)) != guard.receipt_hash(receipt())


# ── Recibos que no se pueden aprobar ────────────────────────────────────────
@pytest.mark.parametrize(
    "changes",
    [
        {"lines": ()},
        {"total": 0},
        {"lines": (line("p1"), line("p2", in_stock=False))},
    ],
    ids=["vacio", "total_cero", "sin_existencias"],
)
def test_no_aprueba_recibos_invalidos(guard: CheckoutGuard, changes: dict[str, Any]) -> None:
    with pytest.raises(ApprovalInvalid):
        guard.approve(receipt(**changes))


async def test_un_recibo_invalido_anula_la_aprobacion_anterior(
    guard: CheckoutGuard, gateway: StubGateway
) -> None:
    old = approve(guard, gateway)
    with pytest.raises(ApprovalInvalid):
        guard.approve(receipt(total=0))
    with pytest.raises(ApprovalInvalid):
        await guard.pay(old)
    assert gateway.place_calls == []


# ── La aprobación: existe, coincide, un solo uso y no vencida ───────────────
async def test_sin_aprobacion_no_paga(guard: CheckoutGuard, gateway: StubGateway) -> None:
    with pytest.raises(ApprovalInvalid):
        await guard.pay(guard.receipt_hash(gateway.cart))
    assert gateway.place_calls == []
    assert gateway.view_calls == []


async def test_hash_distinto_al_aprobado_no_paga(
    guard: CheckoutGuard, gateway: StubGateway
) -> None:
    good = approve(guard, gateway)
    with pytest.raises(ApprovalInvalid):
        await guard.pay("otro-hash")
    assert gateway.place_calls == []
    # Un clic viejo no consume la aprobación vigente.
    await guard.pay(good)
    assert len(gateway.place_calls) == 1


async def test_invalidate_anula_la_aprobacion(guard: CheckoutGuard, gateway: StubGateway) -> None:
    approved = approve(guard, gateway)
    guard.invalidate()
    with pytest.raises(ApprovalInvalid):
        await guard.pay(approved)
    assert gateway.place_calls == []


async def test_aprobacion_de_un_solo_uso(gateway: StubGateway) -> None:
    # En demo no hay bloqueo de tienda: solo la marca de usada impide repetir.
    guard = CheckoutGuard(gateway, demo_mode=True)
    approved = approve(guard, gateway)
    await guard.pay(approved)
    with pytest.raises(ApprovalInvalid, match="ya se usó"):
        await guard.pay(approved)


@pytest.mark.parametrize("seconds", [300, 3600])
async def test_aprobacion_vencida_no_paga(
    guard: CheckoutGuard, gateway: StubGateway, clock: Clock, seconds: int
) -> None:
    approved = approve(guard, gateway)
    clock.advance(seconds=seconds)
    with pytest.raises(ApprovalInvalid, match="venció"):
        await guard.pay(approved)
    assert gateway.place_calls == []
    assert gateway.view_calls == []


async def test_aprobacion_justo_antes_de_vencer_paga(
    guard: CheckoutGuard, gateway: StubGateway, clock: Clock
) -> None:
    approved = approve(guard, gateway)
    clock.advance(seconds=299)
    await guard.pay(approved)
    assert len(gateway.place_calls) == 1


@pytest.mark.parametrize("hook", ["on_view", "on_orders"])
async def test_vence_mientras_se_verifica(
    guard: CheckoutGuard, gateway: StubGateway, clock: Clock, hook: str
) -> None:
    approved = approve(guard, gateway)
    setattr(gateway, hook, lambda: clock.advance(minutes=6))
    with pytest.raises(ApprovalInvalid, match="venció"):
        await guard.pay(approved)
    assert gateway.place_calls == []


@pytest.mark.parametrize("hook", ["on_view", "on_orders"])
async def test_invalidate_mientras_se_verifica(
    guard: CheckoutGuard, gateway: StubGateway, hook: str
) -> None:
    approved = approve(guard, gateway)
    setattr(gateway, hook, guard.invalidate)
    with pytest.raises(ApprovalInvalid):
        await guard.pay(approved)
    assert gateway.place_calls == []


@pytest.mark.parametrize("hook", ["on_view", "on_orders"])
async def test_aprobar_otro_recibo_mientras_se_verifica_no_paga_el_anterior(
    guard: CheckoutGuard, gateway: StubGateway, hook: str
) -> None:
    approved = approve(guard, gateway)
    setattr(gateway, hook, lambda: guard.approve(receipt(total=30000)))
    with pytest.raises(ApprovalInvalid):
        await guard.pay(approved)
    assert gateway.place_calls == []


# ── A9: doble clic ──────────────────────────────────────────────────────────
async def test_doble_clic_llama_una_sola_vez(guard: CheckoutGuard, gateway: StubGateway) -> None:
    approved = approve(guard, gateway)
    results = await asyncio.gather(guard.pay(approved), guard.pay(approved), return_exceptions=True)
    assert len(gateway.place_calls) == 1
    assert sum(isinstance(r, OrderResult) for r in results) == 1
    assert sum(isinstance(r, ApprovalInvalid) for r in results) == 1
    # El candado hace que el segundo clic ni siquiera consulte a Rappi.
    assert len(gateway.view_calls) == 1
    assert gateway.orders_calls == 1


async def test_queda_usada_antes_de_llamar(guard: CheckoutGuard, gateway: StubGateway) -> None:
    # Si la llamada se cancela a medias, esa aprobación no puede volver a cobrar.
    gateway.place_error = asyncio.CancelledError()
    approved = approve(guard, gateway)
    with pytest.raises(asyncio.CancelledError):
        await guard.pay(approved)
    gateway.place_error = None
    with pytest.raises(ApprovalInvalid, match="ya se usó"):
        await guard.pay(approved)
    assert len(gateway.place_calls) == 1


# ── A8: el carrito cambió después de aprobar ────────────────────────────────
@pytest.mark.parametrize(
    "changes",
    [{"total": 30000}, {"address_id": 8}, {"payment_label": "Otra"}, {"store_id": 92}],
)
async def test_si_el_carrito_cambia_no_paga(
    guard: CheckoutGuard, gateway: StubGateway, changes: dict[str, Any]
) -> None:
    approved = approve(guard, gateway)
    gateway.cart = receipt(**changes)
    with pytest.raises(ApprovalInvalid, match="cambió"):
        await guard.pay(approved)
    assert gateway.place_calls == []
    # Y volver al carrito original no revive la aprobación.
    gateway.cart = receipt()
    with pytest.raises(ApprovalInvalid):
        await guard.pay(approved)
    assert gateway.place_calls == []


async def test_si_un_producto_se_agota_no_paga(guard: CheckoutGuard, gateway: StubGateway) -> None:
    approved = approve(guard, gateway)
    gateway.cart = receipt(lines=(line("p1"), line("p2", in_stock=False)))
    with pytest.raises(ApprovalInvalid, match="Agotado en Rappi: "):
        await guard.pay(approved)
    assert gateway.place_calls == []


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RappiUnavailable("x"), RappiUnavailable),
        (TimeoutError(), RappiUnavailable),
        (RappiAuthRequired("x"), RappiAuthRequired),
    ],
)
async def test_si_no_se_puede_releer_el_carrito_no_paga(
    guard: CheckoutGuard, gateway: StubGateway, error: Exception, expected: type[Exception]
) -> None:
    approved = approve(guard, gateway)
    gateway.view_error = error
    with pytest.raises(expected):
        await guard.pay(approved)
    assert gateway.place_calls == []


# ── R5: pedidos activos ─────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("cart_name", "order_name"),
    [
        ("Éxito", "Éxito"),
        ("Éxito", "Éxito, Occidente -91"),
        ("Éxito, Occidente -91", "EXITO"),
        ("Exito - Calle 80", "Éxito (Norte)"),
        ("Éxito", "Almacenes Éxito"),
        ("Éxito Wow", "Éxito"),
        ("Carulla FreshMarket", "Carulla"),
        ("Tiendas D1", "D1"),
        ("Éxito", ""),
        ("Éxito", "Supermercado"),
        ("Olímpica", "Olimpica"),  # solo difieren en la tilde
        ("Éxito Express", "Éxito Wow"),  # misma marca, distinto formato
        ("Turbo Éxito, Chapinero", "Éxito, Occidente -91"),  # marca dentro del nombre
    ],
)
async def test_bloquea_con_pedido_activo_de_la_misma_tienda(
    guard: CheckoutGuard, gateway: StubGateway, cart_name: str, order_name: str
) -> None:
    gateway.cart = receipt(store_name=cart_name)
    gateway.orders = [order("Jumbo", 1), order(order_name, 2)]
    with pytest.raises(ApprovalInvalid, match="pedido activo"):
        await guard.pay(approve(guard, gateway))
    assert gateway.place_calls == []


@pytest.mark.parametrize("other", ["Jumbo", "Carulla Express", "Tiendas Ara", "Olímpica -91"])
async def test_pedido_de_otra_tienda_no_bloquea(
    guard: CheckoutGuard, gateway: StubGateway, other: str
) -> None:
    gateway.cart = receipt(store_name="Éxito Express, Occidente -91")
    gateway.orders = [order(other)]
    await guard.pay(approve(guard, gateway))
    assert len(gateway.place_calls) == 1


async def test_usa_tambien_el_nombre_del_recibo_aprobado(
    guard: CheckoutGuard, gateway: StubGateway
) -> None:
    approved = approve(guard, gateway)
    gateway.cart = receipt(store_name="Otro nombre")
    gateway.orders = [order("Éxito")]
    with pytest.raises(ApprovalInvalid, match="pedido activo"):
        await guard.pay(approved)
    assert gateway.place_calls == []


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RappiUnavailable("x"), RappiUnavailable),
        (ValueError("forma rara"), RappiUnavailable),
        (RappiAuthRequired("x"), RappiAuthRequired),
    ],
)
async def test_si_fallan_los_pedidos_activos_no_paga(
    guard: CheckoutGuard, gateway: StubGateway, error: Exception, expected: type[Exception]
) -> None:
    approved = approve(guard, gateway)
    gateway.orders_error = error
    with pytest.raises(expected):
        await guard.pay(approved)
    assert gateway.place_calls == []


# ── A10: modo demo ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("demo", [True, None, ""])
async def test_modo_demo_nunca_llama_place_order(gateway: StubGateway, demo: Any) -> None:
    # Cualquier valor que no sea exactamente False se trata como demo.
    guard = CheckoutGuard(gateway, demo_mode=demo)
    result = await guard.pay(approve(guard, gateway))
    assert result.simulated
    assert result.order_id is None
    assert "demostración" in result.message
    assert gateway.place_calls == []


async def test_modo_demo_tambien_verifica(gateway: StubGateway) -> None:
    guard = CheckoutGuard(gateway, demo_mode=True)
    gateway.orders = [order("Éxito")]
    with pytest.raises(ApprovalInvalid):
        await guard.pay(approve(guard, gateway))


# ── A13: errores de pago ────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "code",
    [
        "user_has_debt",
        "payment_method_not_chargeable",
        "payment_method_unconfirmed",
        "payment_method_challenge_required",
    ],
)
async def test_error_de_pago_se_propaga_sin_reintentar(
    guard: CheckoutGuard, gateway: StubGateway, code: str
) -> None:
    error = PaymentError(code, url="https://example.test/pagar", amount=12000)
    gateway.place_error = error
    with pytest.raises(PaymentError) as caught:
        await guard.pay(approve(guard, gateway))
    assert caught.value is error
    assert (caught.value.code, caught.value.url, caught.value.amount) == (
        code,
        "https://example.test/pagar",
        12000,
    )
    assert len(gateway.place_calls) == 1


@pytest.mark.parametrize("error", [PaymentError("user_has_debt"), RappiAuthRequired("x")])
async def test_tras_un_rechazo_claro_se_puede_aprobar_de_nuevo(
    guard: CheckoutGuard, gateway: StubGateway, error: Exception
) -> None:
    gateway.place_error = error
    with pytest.raises(type(error)):
        await guard.pay(approve(guard, gateway))
    gateway.place_error = None
    await guard.pay(approve(guard, gateway))
    assert len(gateway.place_calls) == 2


# ── Resultado desconocido ───────────────────────────────────────────────────
@pytest.mark.parametrize(
    "error", [RappiUnavailable("timeout"), TimeoutError(), ValueError("respuesta rara")]
)
async def test_resultado_desconocido_sin_pedido_visible(
    guard: CheckoutGuard, gateway: StubGateway, error: Exception
) -> None:
    gateway.place_error = error
    with pytest.raises(PaymentOutcomeUnknown, match="No vuelvas a pagar"):
        await guard.pay(approve(guard, gateway))
    assert len(gateway.place_calls) == 1
    assert gateway.orders_calls == 2  # antes de pagar y después de la falla


async def test_resultado_desconocido_con_pedido_visible(
    guard: CheckoutGuard, gateway: StubGateway
) -> None:
    gateway.place_error = RappiUnavailable("timeout")
    gateway.orders_after = [order("Jumbo", 1), order("Éxito, Occidente -91", 777)]
    result = await guard.pay(approve(guard, gateway))
    assert result.order_id == 777
    assert not result.simulated
    assert "No vuelvas a pagar" in result.message
    assert len(gateway.place_calls) == 1


async def test_resultado_desconocido_y_falla_la_consulta(
    guard: CheckoutGuard, gateway: StubGateway
) -> None:
    gateway.place_error = RappiUnavailable("timeout")
    gateway.orders_error_after = RappiUnavailable("caído")
    with pytest.raises(PaymentOutcomeUnknown, match="No vuelvas a pagar"):
        await guard.pay(approve(guard, gateway))
    assert len(gateway.place_calls) == 1


def test_resultado_desconocido_es_un_error_de_rappi() -> None:
    assert issubclass(PaymentOutcomeUnknown, RappiUnavailable)


# ── Bloqueo temporal mientras Rappi puede no mostrar aún el pedido ──────────
@pytest.mark.parametrize("error", [None, RappiUnavailable("timeout")])
async def test_no_permite_otro_pago_inmediato_a_la_misma_tienda(
    guard: CheckoutGuard, gateway: StubGateway, clock: Clock, error: Exception | None
) -> None:
    gateway.place_error = error
    if error:
        with pytest.raises(PaymentOutcomeUnknown):
            await guard.pay(approve(guard, gateway))
        gateway.place_error = None
    else:
        await guard.pay(approve(guard, gateway))
    # Aunque se anule y se apruebe de nuevo, y Rappi no muestre el pedido.
    guard.invalidate()
    clock.advance(minutes=14)
    with pytest.raises(ApprovalInvalid, match="Hace poco"):
        await guard.pay(approve(guard, gateway))
    assert len(gateway.place_calls) == 1
    # Pasado el plazo, la consulta de pedidos activos vuelve a ser la defensa.
    clock.advance(minutes=1)
    await guard.pay(approve(guard, gateway))
    assert len(gateway.place_calls) == 2


@pytest.mark.parametrize(
    "changes", [{"store_name": "Nombre nuevo"}, {"store_id": 5}], ids=["mismo_id", "mismo_nombre"]
)
async def test_bloqueo_reconoce_la_tienda_por_id_o_nombre(
    guard: CheckoutGuard, gateway: StubGateway, changes: dict[str, Any]
) -> None:
    await guard.pay(approve(guard, gateway))
    gateway.cart = receipt(**changes)
    with pytest.raises(ApprovalInvalid, match="Hace poco"):
        await guard.pay(approve(guard, gateway))
    assert len(gateway.place_calls) == 1


async def test_bloqueo_no_afecta_otra_tienda(guard: CheckoutGuard, gateway: StubGateway) -> None:
    await guard.pay(approve(guard, gateway))
    gateway.cart = receipt(store_id=5, store_name="Jumbo")
    await guard.pay(approve(guard, gateway))
    assert len(gateway.place_calls) == 2
