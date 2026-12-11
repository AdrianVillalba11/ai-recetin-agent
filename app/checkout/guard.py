"""Control de pago (spec 06). Gasta dinero real: ante cualquier duda, no se paga."""

import asyncio
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from app.checkout.store_names import same_store
from app.domain.errors import (
    ApprovalInvalid,
    PaymentError,
    PaymentOutcomeUnknown,
    RappiAuthRequired,
    RappiUnavailable,
)
from app.domain.models import ActiveOrder, Approval, OrderResult, Receipt
from app.domain.ports import RappiGateway

# ── Plazos ──────────────────────────────────────────────────────────────────
# Cuánto dura una aprobación y cuánto se bloquea una tienda tras enviar un
# pedido, por si Rappi tarda en mostrarlo entre los pedidos activos.
APPROVAL_TTL = timedelta(minutes=5)
RESUBMIT_HOLD = timedelta(minutes=15)

# ── Mensajes para el usuario ────────────────────────────────────────────────
_NO_APPROVAL = "No hay una aprobación vigente para este recibo. Revísalo y apruébalo de nuevo."
_USED = "Esta aprobación ya se usó. Para pagar otra vez, aprueba el recibo de nuevo."
_EXPIRED = "La aprobación venció. Revisa el recibo y apruébalo de nuevo."
_CHANGED = "El recibo cambió después de aprobarlo. No se pagó: revisa el recibo nuevo."
_EMPTY = "El carrito está vacío: no se puede aprobar ni pagar."
_ZERO = "El total del recibo es cero: no se puede aprobar ni pagar."
_OUT_OF_STOCK = "Agotado en Rappi: {names}. Quítalo o cámbialo antes de pagar."
_CART_FAILED = "No se pudo volver a consultar el carrito. No se hizo ningún pedido."
_ORDERS_FAILED = "No se pudo comprobar si hay pedidos activos. No se hizo ningún pedido."
_ACTIVE_ORDER = "Ya hay un pedido activo de esta tienda. No se hizo un pedido nuevo."
_RECENT = (
    "Hace poco se envió un pedido a esta tienda. Revisa tus pedidos en Rappi antes de repetirlo; "
    "no se hizo un pedido nuevo."
)
_DEMO = "Modo demostración: no se hizo ningún pedido ni se cobró nada."
_UNKNOWN_FOUND = (
    "Rappi no confirmó el pago, pero aparece un pedido activo de esta tienda. "
    "No vuelvas a pagar: revisa ese pedido en Rappi."
)
_UNKNOWN = (
    "Rappi no confirmó el pago y no sabemos si el pedido se hizo. "
    "No vuelvas a pagar hasta revisar tus pedidos en Rappi."
)


class CheckoutGuard:
    """Una instancia por sesión de usuario: guarda su aprobación y su candado."""

    # ── Estado de la sesión ─────────────────────────────────────────────────
    # La demo solo se apaga con False literal; cualquier otro valor no cobra.
    def __init__(
        self,
        gateway: RappiGateway,
        demo_mode: bool,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._gateway = gateway
        self._demo_mode = demo_mode is not False
        self._clock = clock
        self._lock = asyncio.Lock()
        # La aprobación vigente junto con el recibo que el usuario vio.
        self._current: tuple[Approval, Receipt] | None = None
        # Tiendas con un pedido enviado hace poco: (id, nombre, hasta cuándo).
        self._holds: list[tuple[int, str, datetime]] = []

    # ── Huella del recibo ───────────────────────────────────────────────────
    # Resume todo lo que, si cambia, anula la aprobación (R3). Las líneas se
    # ordenan porque Rappi puede devolverlas en otro orden sin que nada cambie.
    def receipt_hash(self, receipt: Receipt) -> str:
        lines = sorted(
            (line.product_id, line.units, line.unit_price, line.line_total)
            for line in receipt.lines
        )
        data = [
            receipt.store_id,
            receipt.store_type,
            lines,
            receipt.total,
            receipt.address_id,
            receipt.payment_label,
        ]
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()

    # ── Aprobación ──────────────────────────────────────────────────────────
    # El clic del usuario sobre un recibo. Primero se descarta la aprobación
    # anterior, para que un recibo rechazado no deje viva la vieja.
    def approve(self, receipt: Receipt) -> Approval:
        self.invalidate()
        self._check_payable(receipt)
        now = self._clock()
        approval = Approval(
            receipt_hash=self.receipt_hash(receipt),
            created_at=now,
            expires_at=now + APPROVAL_TTL,
        )
        self._current = (approval, receipt)
        return approval

    # ── Anulación ───────────────────────────────────────────────────────────
    # La usa el orquestador cuando cambia la receta, la tienda o el carrito. No
    # borra los bloqueos: un pedido ya enviado sigue enviado.
    def invalidate(self) -> None:
        self._current = None

    # ── Pago ────────────────────────────────────────────────────────────────
    # El candado hace que un doble clic se atienda de a uno: el segundo llega
    # cuando la aprobación ya está usada.
    async def pay(self, receipt_hash: str) -> OrderResult:
        async with self._lock:
            return await self._pay_locked(receipt_hash)

    async def _pay_locked(self, receipt_hash: str) -> OrderResult:
        # 1. La aprobación existe, es de este recibo, no se usó y no venció.
        if self._current is None or self._current[0].receipt_hash != receipt_hash:
            raise ApprovalInvalid(_NO_APPROVAL)
        approval, approved = self._current
        self._check_usable(approval)

        # 2. El carrito de Rappi sigue siendo el aprobado y todo está disponible.
        # Si cambió, la aprobación se descarta aunque luego vuelva a ser igual.
        fresh = await self._read_cart(approved.store_type)
        if self.receipt_hash(fresh) != approval.receipt_hash:
            self.invalidate()
            raise ApprovalInvalid(_CHANGED)
        self._check_payable(fresh)

        # 3. No hay un pedido en curso, ni uno recién enviado, de la tienda (R5).
        names = (approved.store_name, fresh.store_name)
        if self._find_order(await self._read_orders(), names) is not None:
            self.invalidate()
            raise ApprovalInvalid(_ACTIVE_ORDER)
        self._check_holds(fresh)

        # 4. Mientras se consultaba a Rappi, la sesión pudo anular o reemplazar
        # la aprobación, o esta pudo vencer: se comprueba otra vez.
        if self._current is None or self._current[0] is not approval:
            raise ApprovalInvalid(_NO_APPROVAL)
        self._check_usable(approval)

        # 5. Se marca usada ANTES de llamar: si algo falla a medias (incluso una
        # cancelación), esta aprobación no puede cobrar dos veces.
        self._current = (approval.model_copy(update={"used": True}), approved)

        # 6. En demo termina aquí, sin llamar a Rappi (R4).
        if self._demo_mode:
            return OrderResult(simulated=True, message=_DEMO)

        # 7. Cobro real.
        return await self._place_once(fresh, names)

    # ── La única llamada que cobra ──────────────────────────────────────────
    # Se llama una sola vez y nunca se reintenta (R6). El bloqueo se pone antes
    # y solo se quita si Rappi dice claramente que no hubo pedido.
    async def _place_once(self, receipt: Receipt, names: tuple[str, str]) -> OrderResult:
        hold = (receipt.store_id, receipt.store_name, self._clock() + RESUBMIT_HOLD)
        self._holds.append(hold)
        try:
            return await self._gateway.place_order(receipt.store_type)
        except (PaymentError, RappiAuthRequired):
            # Rechazo explícito: sube intacto (con código, enlace y monto).
            self._holds.remove(hold)
            raise
        except Exception as error:
            # Tiempo agotado, caída o respuesta rara: el pedido pudo hacerse.
            return await self._report_unknown(names, error)

    # ── Resultado desconocido ───────────────────────────────────────────────
    # Solo se consulta (nunca se vuelve a pagar) y se informa lo que se ve. Antes
    # de pagar no había pedido de esta tienda, así que uno que aparezca es nuevo.
    async def _report_unknown(self, names: tuple[str, str], error: Exception) -> OrderResult:
        try:
            order = self._find_order(await self._gateway.active_orders(), names)
        except Exception:
            order = None
        if order is None:
            raise PaymentOutcomeUnknown(_UNKNOWN) from error
        return OrderResult(order_id=order.order_id, message=_UNKNOWN_FOUND)

    # ── Verificaciones ──────────────────────────────────────────────────────
    # Un recibo solo se puede aprobar o pagar si tiene líneas, cuesta algo y no
    # trae productos agotados.
    def _check_payable(self, receipt: Receipt) -> None:
        if not receipt.lines:
            raise ApprovalInvalid(_EMPTY)
        if receipt.total <= 0:
            raise ApprovalInvalid(_ZERO)
        sold_out = [line.name for line in receipt.lines if not line.in_stock]
        if sold_out:
            raise ApprovalInvalid(_OUT_OF_STOCK.format(names=", ".join(sold_out)))

    # Un solo uso y con vencimiento: en el instante exacto del límite ya venció.
    def _check_usable(self, approval: Approval) -> None:
        if approval.used:
            raise ApprovalInvalid(_USED)
        if self._clock() >= approval.expires_at:
            raise ApprovalInvalid(_EXPIRED)

    # Bloquea si hace poco se envió un pedido a la misma tienda (por id o nombre),
    # aunque Rappi todavía no lo liste.
    def _check_holds(self, receipt: Receipt) -> None:
        now = self._clock()
        for store_id, store_name, until in self._holds:
            if now < until and (
                store_id == receipt.store_id or same_store(store_name, receipt.store_name)
            ):
                raise ApprovalInvalid(_RECENT)

    # Todo pedido que Rappi liste como activo cuenta, sin interpretar su estado.
    def _find_order(self, orders: list[ActiveOrder], names: tuple[str, str]) -> ActiveOrder | None:
        for order in orders:
            if any(same_store(order.store_name, name) for name in names):
                return order
        return None

    # ── Lecturas previas al cobro ───────────────────────────────────────────
    # Si fallan no se paga. La falta de sesión sube tal cual para pedir login;
    # cualquier otra falla se traduce a un mensaje claro.
    async def _read_cart(self, store_type: str) -> Receipt:
        try:
            return await self._gateway.view_cart(store_type)
        except RappiAuthRequired:
            raise
        except Exception as error:
            raise RappiUnavailable(_CART_FAILED) from error

    async def _read_orders(self) -> list[ActiveOrder]:
        try:
            return await self._gateway.active_orders()
        except RappiAuthRequired:
            raise
        except Exception as error:
            raise RappiUnavailable(_ORDERS_FAILED) from error
