"""Traduce las tools del MCP de Rappi a los modelos del dominio (spec 02).

No conoce HTTP ni OAuth: recibe una función que llama una tool y devuelve un dict.
No decide nada de negocio. Todo lo que no tenga la forma esperada es
`RappiUnavailable`.

Formas marcadas con SUPUESTO: no se han visto contra Rappi real.
"""

import asyncio
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from pydantic import ValidationError

from app.domain.errors import PaymentError, RappiAuthRequired, RappiRateLimited, RappiUnavailable
from app.domain.models import (
    ActiveOrder,
    Address,
    CartLine,
    OrderResult,
    Product,
    Receipt,
    ReceiptLine,
    StoreResult,
)

ToolCaller = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]

# ── Límites ─────────────────────────────────────────────────────────────────
# Solo estas tools pueden salir de la aplicación. Las que cambian pago, cupón,
# propina o país no están: así ningún error de código puede llamarlas.
ALLOWED_TOOLS = frozenset(
    {
        "whoami",
        "get_user_addresses",
        "get_user_preferences",
        "search_stores_products_available",
        "create_shopping_cart",
        "view_cart",
        "get_active_orders",
        "place_order",
        "get_manual_checkout_link",
        "get_pay_debt_link",
    }
)
TIMEOUT_SECONDS = 15.0
# Tope propio de búsquedas, por debajo del límite que se observó en Rappi.
SEARCHES_PER_WINDOW = 20
SEARCH_WINDOW_SECONDS = 60.0
MAX_RATE_WAIT_SECONDS = 45.0
MAX_READ_RETRIES = 2
BACKOFF_SECONDS = 0.5

PAYMENT_CODES = frozenset(
    {
        "user_has_debt",
        "payment_method_not_chargeable",
        "payment_method_unconfirmed",
        "payment_method_challenge_required",
    }
)
# SUPUESTO: nombres posibles del enlace en las respuestas de pago y de enlaces.
LINK_KEYS = ("pay_debt_url", "manual_checkout_url", "checkout_url", "magic_link", "url", "link")


# ── Lectura defensiva de las respuestas ─────────────────────────────────────
# Cada ayudante exige un tipo concreto; si no se cumple, la respuesta no sirve.
def _bad(what: str) -> RappiUnavailable:
    # El mensaje nombra el campo, nunca su valor: puede traer datos personales.
    return RappiUnavailable(f"Respuesta inesperada de Rappi: {what}")


def _dict(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _bad(what)
    return value


def _list(value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise _bad(what)
    return value


def _str(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise _bad(what)
    return value


def _ident(value: Any, what: str) -> str:
    if isinstance(value, bool) or not isinstance(value, int | str) or value == "":
        raise _bad(what)
    return str(value)


def _int(value: Any, what: str) -> int:
    number = _number(value, what)
    if number != int(number):
        raise _bad(what)
    return int(number)


def _number(value: Any, what: str) -> float:
    # Rappi mezcla números y textos como "66200.0".
    if isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", value):
        value = float(value)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _bad(what)
    if value != value or value in (float("inf"), float("-inf")):
        raise _bad(what)
    return float(value)


def _money(value: Any, what: str) -> int:
    """Acepta un número o un objeto {amount}; devuelve pesos enteros no negativos."""
    if isinstance(value, dict):
        value = value.get("amount")
    amount = round(_number(value, what))
    if amount < 0:
        raise _bad(what)
    return amount


def _success(response: Any, what: str, *also: str) -> dict[str, Any]:
    data = _dict(response, what)
    if data.get("status") not in ("success", *also):
        raise _bad(f"{what}.status")
    return data


def _eta_minutes(value: Any) -> int | None:
    # SUPUESTO: llega como número o texto ("30-40 min"). Se toma el mayor.
    # Es informativo: si no se entiende, se omite en vez de fallar.
    if isinstance(value, int | float) and not isinstance(value, bool) and value >= 0:
        return round(value)
    if isinstance(value, str):
        numbers = [int(n) for n in re.findall(r"\d+", value)]
        return max(numbers) if numbers else None
    return None


def _safe_url(source: dict[str, Any]) -> str | None:
    # Solo enlaces https: el enlace termina en un botón de la interfaz.
    for container in (source, source.get("data")):
        if isinstance(container, dict):
            for key in LINK_KEYS:
                url = container.get(key)
                if isinstance(url, str) and url.startswith("https://"):
                    return url
    return None


def _debt(source: dict[str, Any]) -> int | None:
    debt = source.get("debt")
    if not isinstance(debt, dict):
        return None
    try:
        return _money(debt.get("total"), "debt.total")
    except RappiUnavailable:
        return None


# ── Traductores ─────────────────────────────────────────────────────────────
def _product(raw: Any) -> Product:
    item = _dict(raw, "product")
    # SUPUESTO: product_id es el id que acepta el carrito (es el mismo que
    # devuelve view_cart). `id` solo se usa si product_id no viene.
    presentation = item.get("presentation")
    return Product(
        product_id=_ident(item.get("product_id", item.get("id")), "product.id"),
        name=_str(item.get("name"), "product.name"),
        price=_money(item.get("price"), "product.price"),
        presentation=None if presentation in (None, "") else _str(presentation, "presentation"),
        sale_type=_str(item.get("sale_type") or "U", "product.sale_type"),
        in_stock=item.get("in_stock", True),
    )


def _store(raw: Any) -> StoreResult:
    store = _dict(raw, "store")
    return StoreResult(
        store_id=_int(store.get("store_id"), "store_id"),
        store_type=_str(store.get("store_type"), "store_type"),
        name=_str(store.get("store_name"), "store_name"),
        delivery_now=store.get("delivery_now", False),
        products=tuple(_product(p) for p in _list(store.get("products"), "products")),
    )


def _line(raw: Any) -> ReceiptLine:
    item = _dict(raw, "products_summary")
    return ReceiptLine(
        product_id=_ident(item.get("product_id"), "line.product_id"),
        name=_str(item.get("name"), "line.name"),
        units=_int(item.get("units"), "line.units"),
        unit_price=_money(item.get("price"), "line.price"),
        line_total=_money(item.get("line_total_money"), "line.total"),
        in_stock=item.get("in_stock", True),
    )


def _receipt(response: Any, store_type: str) -> Receipt:
    cart = _dict(_success(response, "view_cart").get("cart_data"), "cart_data")
    if cart.get("store_type") != store_type:
        raise _bad("cart_data.store_type")
    # Con el carrito vacío o un store_type equivocado, `store` llega como {}.
    store = _dict(cart.get("store"), "cart_data.store")
    totals = _dict(cart.get("cart_totals"), "cart_totals")
    subvalues = {
        entry.get("type"): entry.get("raw_value")
        for entry in (_dict(e, "sub_values") for e in _list(totals.get("sub_values"), "sub_values"))
    }

    # Se prefiere el campo *_money y, si falta, el desglose de cart_totals.
    def amount(field: str, fallback: Any) -> int:
        value = cart.get(field)
        return _money(fallback if value is None else value, field)

    discount = cart.get("discount_money")
    if isinstance(discount, dict):
        discount = discount.get("amount")
    payment = _dict(cart.get("payment_method") or {}, "payment_method")
    lines = tuple(_line(x) for x in _list(cart.get("products_summary"), "products_summary"))
    if not lines:
        raise _bad("products_summary")
    return Receipt(
        store_id=_int(store.get("id"), "store.id"),
        store_type=store_type,
        store_name=_str(store.get("name"), "store.name"),
        lines=lines,
        subtotal=amount("subtotal_money", subvalues.get("product_total")),
        delivery=amount("delivery_money", subvalues.get("shipping")),
        service_fee=amount("service_fee_money", subvalues.get("service_fee")),
        tip=amount("tip_money", 0),
        # SUPUESTO: el descuento puede venir con signo negativo.
        discount=0 if discount is None else round(abs(_number(discount, "discount_money"))),
        total=amount("total_money", totals.get("total")),
        eta_minutes=_eta_minutes(store.get("eta")),
        address_id=_int(
            _dict(cart.get("delivery_address"), "delivery_address").get("id"), "address.id"
        ),
        payment_label=str(payment.get("payment_label") or ""),
    )


def _active_order(raw: Any) -> ActiveOrder:
    # SUPUESTO: forma nunca vista con un pedido en curso.
    order = _dict(raw, "active_orders")
    store = order.get("store")
    name = order.get("store_name") or (store.get("name") if isinstance(store, dict) else None)
    return ActiveOrder(
        order_id=_int(order.get("order_id", order.get("id")), "order.id"),
        store_name=str(name or ""),
        state=_str(order.get("state"), "order.state"),
    )


def _order_id(response: dict[str, Any]) -> int | None:
    # SUPUESTO: el id puede venir en la raíz, en `data` o en `order`.
    for container in (response, response.get("data"), response.get("order")):
        if isinstance(container, dict):
            value = container.get("order_id", container.get("id"))
            if value is not None:
                try:
                    return _int(value, "order_id")
                except RappiUnavailable:
                    # El pedido ya se hizo: un id raro no debe parecer un fallo.
                    return None
    return None


class McpRappiGateway:
    """Implementa `app.domain.ports.RappiGateway` sobre las tools del MCP."""

    def __init__(
        self,
        call_tool: ToolCaller,
        *,
        timeout: float = TIMEOUT_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_stores: int = 5,
        max_products: int = 10,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._call_tool = call_tool
        self.timeout = timeout
        self._sleep = sleep
        self._max_stores = max_stores
        self._max_products = max_products
        self._clock = clock
        self._searched_at: deque[float] = deque()
        self._pace = asyncio.Lock()

    # ── Llamadas ────────────────────────────────────────────────────────────
    # Un solo intento, con lista permitida y tiempo máximo. Cualquier fallo que
    # no sea de sesión se convierte en RappiUnavailable sin copiar su texto.
    async def _call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in ALLOWED_TOOLS:
            raise RappiUnavailable(f"Tool no permitida: {name}")
        try:
            async with asyncio.timeout(self.timeout):
                return await self._call_tool(name, arguments)
        except (RappiAuthRequired, RappiUnavailable):
            raise
        except TimeoutError:
            raise RappiUnavailable(f"Rappi tardó demasiado ({name})") from None
        except Exception:
            raise RappiUnavailable(f"Rappi no respondió ({name})") from None

    # Rappi limita las consultas. Se permite una ráfaga y, al llegar al tope de la
    # ventana, se espera en vez de provocar el rechazo.
    async def _wait_turn(self) -> None:
        async with self._pace:
            while True:
                now = self._clock()
                while self._searched_at and now - self._searched_at[0] >= SEARCH_WINDOW_SECONDS:
                    self._searched_at.popleft()
                if len(self._searched_at) < SEARCHES_PER_WINDOW:
                    self._searched_at.append(now)
                    return
                await self._sleep(SEARCH_WINDOW_SECONDS - (now - self._searched_at[0]))

    # Las lecturas no cambian nada en Rappi, así que se pueden repetir.
    async def _read(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(MAX_READ_RETRIES):
            try:
                return await self._call(name, arguments)
            except RappiRateLimited as error:
                await self._sleep(min(error.retry_after, MAX_RATE_WAIT_SECONDS))
            except RappiUnavailable:
                if name not in ALLOWED_TOOLS:
                    raise
                await self._sleep(BACKOFF_SECONDS * 2**attempt)
        return await self._call(name, arguments)

    # ── Consultas ───────────────────────────────────────────────────────────
    async def active_address(self) -> Address:
        response = _success(await self._read("get_user_addresses", {}), "addresses")
        raw = _dict(response.get("active_address"), "active_address")
        try:
            return Address(
                id=_int(raw.get("id"), "address.id"),
                label=str(raw.get("tag") or raw.get("address") or ""),
                lat=_number(raw.get("lat"), "address.lat"),
                lng=_number(raw.get("lng"), "address.lng"),
            )
        except ValidationError:
            raise _bad("active_address") from None

    async def preferences(self) -> dict[str, list[str]]:
        response = _success(await self._read("get_user_preferences", {}), "preferences")
        data = _dict(response.get("data"), "preferences.data")
        return {
            str(key): [_str(v, "preference") for v in _list(values, "preference")]
            for key, values in data.items()
        }

    async def search_market(
        self, query: str, address: Address, store_id: int | None = None
    ) -> list[StoreResult]:
        arguments: dict[str, Any] = {
            "lat": address.lat,
            "lng": address.lng,
            "query": query,
            "vertical": "market",
            "max_stores": self._max_stores,
            "max_products": self._max_products,
        }
        if store_id is not None:
            arguments["store_id"] = store_id
        await self._wait_turn()
        response = _success(
            await self._read("search_stores_products_available", arguments), "search", "no_results"
        )
        if response["status"] == "no_results":
            return []
        try:
            return [_store(s) for s in _list(response.get("stores"), "stores")]
        except ValidationError:
            raise _bad("stores") from None

    async def view_cart(self, store_type: str) -> Receipt:
        response = await self._read("view_cart", {"store_type": store_type})
        try:
            return _receipt(response, store_type)
        except ValidationError:
            raise _bad("cart_data") from None

    async def active_orders(self) -> list[ActiveOrder]:
        response = _success(await self._read("get_active_orders", {}), "orders", "no_results")
        try:
            return [_active_order(o) for o in _list(response.get("active_orders"), "orders")]
        except ValidationError:
            raise _bad("active_orders") from None

    # ── Escrituras: un solo intento ─────────────────────────────────────────
    async def create_cart(
        self, store: StoreResult, lines: Sequence[CartLine], address_id: int
    ) -> None:
        arguments = {
            "store_id": store.store_id,
            "store_type": store.store_type,
            "address_id": address_id,
            "products": [
                {"id": line.product_id, "units": line.units, "toppings": []} for line in lines
            ],
        }
        _success(await self._call("create_shopping_cart", arguments), "create_cart")

    async def place_order(self, store_type: str) -> OrderResult:
        """Cobra de verdad. Se llama una sola vez, pase lo que pase."""
        response = _dict(
            await self._call("place_order", {"confirm": True, "store_type": store_type}),
            "place_order",
        )
        data = response.get("data")
        nested = data if isinstance(data, dict) else {}
        code = response.get("error_code") or nested.get("error_code")
        if code:
            # Un código desconocido no garantiza que no se cobró: queda como
            # resultado desconocido y el control de pago revisa los pedidos.
            if code not in PAYMENT_CODES:
                raise _bad("place_order.error_code")
            raise await self._payment_error(str(code), {**nested, **response}, store_type)
        _success(response, "place_order")
        return OrderResult(order_id=_order_id(response), message=str(response.get("message") or ""))

    # ── Salida para un pago rechazado ───────────────────────────────────────
    # Si la respuesta no trae enlace, se pide. Si también falla, el error de
    # pago se informa igual: lo importante es que el pedido no se hizo.
    async def _payment_error(
        self, code: str, response: dict[str, Any], store_type: str
    ) -> PaymentError:
        url, amount = _safe_url(response), _debt(response)
        if url is None:
            tool = "get_pay_debt_link" if code == "user_has_debt" else "get_manual_checkout_link"
            try:
                link = _dict(await self._read(tool, {"store_type": store_type}), tool)
            except (RappiUnavailable, RappiAuthRequired):
                pass
            else:
                url = _safe_url(link)
                amount = amount if amount is not None else _debt(link)
        return PaymentError(code, url, amount if code == "user_has_debt" else None)
