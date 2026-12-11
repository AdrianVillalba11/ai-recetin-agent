"""Gateway falso para pruebas y modo sin conexión: un escenario de lasaña.

Todos los datos son inventados: tiendas, productos, precios, dirección y medio
de pago. Las búsquedas devuelven a propósito productos que no corresponden,
como hace Rappi. Se puede simular cualquier falla con `fail`.
"""

import unicodedata
from collections.abc import Sequence

from app.domain.errors import RappiUnavailable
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

# ── Catálogo ────────────────────────────────────────────────────────────────
# (palabras que lo hacen aparecer, id, nombre, precio, presentación). Un
# producto "ruido" aparece con palabras que no describen lo que es.
_Item = tuple[str, str, str, int, str | None]

_CATALOG: dict[tuple[int, str, str], tuple[_Item, ...]] = {
    (101, "hiper", "Hiper Ejemplo Norte"): (
        ("lasana pasta", "1001", "Pasta para lasaña 400 g", 8900, "400 g"),
        ("lasana salsa", "1002", "Salsa para lasaña 400 g", 7600, "400 g"),
        ("carne molida res", "1003", "Carne molida de res 500 g", 16900, "500 g"),
        ("carne molida", "1004", "Carne vegetal molida 300 g", 14500, "300 g"),
        ("salsa tomate", "1005", "Salsa de tomate natural 500 g", 6800, "500 g"),
        ("mozzarella queso", "1006", "Queso mozzarella tajado 450 g", 18900, "450 g"),
        ("mozzarella queso", "1007", "Queso campesino 500 g", 12900, "500 g"),
        ("parmesano queso", "1008", "Queso parmesano rallado 100 g", 9800, "100 g"),
        ("cebolla", "1009", "Cebolla cabezona 1 kg", 3900, "1 kg"),
        ("cebolla", "1010", "Papas sabor crema y cebolla 150 g", 5400, "150 g"),
        ("ajo", "1011", "Ajo malla 3 unidades", 2900, "3 und"),
        ("leche", "1012", "Leche entera 1 L", 4300, "1000 ml"),
        ("leche", "1013", "Arequipe de leche 250 g", 6200, "250 g"),
        ("mantequilla", "1014", "Mantequilla con sal 250 g", 9100, "250 g"),
        ("harina trigo", "1015", "Harina de trigo 1 kg", 3800, "1 kg"),
        ("sal", "1016", "Sal refinada 1 kg", 2100, "1 kg"),
    ),
    (202, "market", "Super Ejemplo Centro"): (
        ("lasana pasta", "2001", "Láminas de lasaña precocidas 250 g", 7900, "250 g"),
        ("lasana", "2002", "Lasaña de pollo congelada 350 g", 13900, "350 g"),
        ("carne molida res", "2003", "Carne molida especial 500 g", 18500, "500 g"),
        ("salsa tomate", "2004", "Pasta de tomate 200 g", 4100, "200 g"),
        ("mozzarella queso", "2005", "Queso mozzarella bloque 400 g", 17500, "400 g"),
        ("queso parmesano mozzarella", "2006", "Queso doble crema 400 g", 15900, "400 g"),
        ("cebolla", "2007", "Cebolla larga 500 g", 2800, "500 g"),
        ("leche", "2008", "Leche deslactosada 900 ml", 4600, "900 ml"),
        ("mantequilla", "2009", "Margarina 250 g", 5200, "250 g"),
    ),
    (303, "express", "Express Ejemplo Sur"): (
        ("mozzarella queso", "3001", "Dedos de queso apanados 300 g", 11900, None),
        ("salsa tomate", "3002", "Salsa de tomate 400 g", 7200, "400 g"),
        ("leche", "3003", "Leche entera 1 L", 5100, "1000 ml"),
        ("cebolla", "3004", "Cebolla en polvo 50 g", 3300, "50 g"),
    ),
}

_ADDRESS = Address(id=1, label="Casa de ejemplo", lat=4.65, lng=-74.06)
_DELIVERY, _SERVICE_FEE, _ETA = 3900, 2500, 40
_PAYMENT_LABEL = "Tarjeta de ejemplo"
_METHODS = frozenset(
    {
        "active_address",
        "preferences",
        "search_market",
        "create_cart",
        "view_cart",
        "active_orders",
        "place_order",
    }
)


def _words(text: str) -> set[str]:
    # Sin tildes ni mayúsculas, para que "Lasaña" y "lasana" coincidan.
    plain = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return set(plain.split())


class FakeRappiGateway:
    """Implementa `RappiGateway` en memoria, con registro de llamadas."""

    def __init__(self, preferences: dict[str, list[str]] | None = None) -> None:
        self.calls: list[str] = []
        self.orders: list[ActiveOrder] = []  # se puede precargar para probar R5
        self.out_of_stock: set[str] = set()
        self._preferences = preferences or {}
        self._prices: dict[str, int] = {}
        self._failures: dict[str, list[tuple[Exception, bool]]] = {}
        self._always: dict[str, Exception] = {}
        self._carts: dict[str, tuple[StoreResult, tuple[CartLine, ...], int]] = {}  # por tipo

    # ── Control desde las pruebas ───────────────────────────────────────────
    def fail(
        self,
        method: str,
        error: Exception,
        *,
        times: int | None = 1,
        after_effect: bool = False,
    ) -> None:
        """Hace que `method` falle `times` veces (None: siempre).

        Con `after_effect`, `place_order` crea el pedido y luego falla: es el
        caso de resultado desconocido (por ejemplo, un tiempo agotado).
        """
        if method not in _METHODS:
            raise ValueError(f"Método desconocido: {method}")
        if times is None:
            self._always[method] = error
        else:
            self._failures.setdefault(method, []).extend([(error, after_effect)] * times)

    def set_price(self, product_id: str, price: int) -> None:
        """Simula un cambio de precio entre la aprobación y el pago."""
        self._prices[product_id] = price

    def count(self, method: str) -> int:
        return self.calls.count(method)

    def _enter(self, method: str) -> Exception | None:
        # Registra la llamada y lanza la falla programada, si la hay.
        self.calls.append(method)
        if method in self._always:
            raise self._always[method]
        queue = self._failures.get(method)
        if queue:
            error, after_effect = queue.pop(0)
            if not after_effect:
                raise error
            return error
        return None

    def _product(self, item: _Item) -> Product:
        _, product_id, name, price, presentation = item
        return Product(
            product_id=product_id,
            name=name,
            price=self._prices.get(product_id, price),
            presentation=presentation,
            in_stock=product_id not in self.out_of_stock,
        )

    # ── Consultas ───────────────────────────────────────────────────────────
    async def active_address(self) -> Address:
        self._enter("active_address")
        return _ADDRESS

    async def preferences(self) -> dict[str, list[str]]:
        self._enter("preferences")
        return {key: list(values) for key, values in self._preferences.items()}

    async def search_market(
        self, query: str, address: Address, store_id: int | None = None
    ) -> list[StoreResult]:
        self._enter("search_market")
        wanted = _words(query)
        results = []
        for (identifier, store_type, name), items in _CATALOG.items():
            if store_id is not None and identifier != store_id:
                continue
            products = tuple(self._product(i) for i in items if wanted & _words(i[0]))
            if products:
                results.append(
                    StoreResult(
                        store_id=identifier,
                        store_type=store_type,
                        name=name,
                        delivery_now=True,
                        products=products,
                    )
                )
        return results

    # ── Carrito ─────────────────────────────────────────────────────────────
    async def create_cart(
        self, store: StoreResult, lines: Sequence[CartLine], address_id: int
    ) -> None:
        self._enter("create_cart")
        self._carts[store.store_type] = (store, tuple(lines), address_id)

    async def view_cart(self, store_type: str) -> Receipt:
        self._enter("view_cart")
        # Igual que el real: sin carrito o con otro tipo de tienda no hay recibo.
        cart = self._carts.get(store_type)
        if cart is None or not cart[1]:
            raise RappiUnavailable("No hay carrito para ese tipo de tienda")
        store, cart_lines, address_id = cart
        catalog = {
            item[1]: item
            for (identifier, _, _), items in _CATALOG.items()
            if identifier == store.store_id
            for item in items
        }
        lines = []
        for line in cart_lines:
            if line.product_id not in catalog:
                raise RappiUnavailable("El producto no es de esa tienda")
            product = self._product(catalog[line.product_id])
            lines.append(
                ReceiptLine(
                    product_id=product.product_id,
                    name=product.name,
                    units=line.units,
                    unit_price=product.price,
                    line_total=product.price * line.units,
                    in_stock=product.in_stock,
                )
            )
        subtotal = sum(line.line_total for line in lines)
        return Receipt(
            store_id=store.store_id,
            store_type=store.store_type,
            store_name=store.name,
            lines=tuple(lines),
            subtotal=subtotal,
            delivery=_DELIVERY,
            service_fee=_SERVICE_FEE,
            total=subtotal + _DELIVERY + _SERVICE_FEE,
            eta_minutes=_ETA,
            address_id=address_id,
            payment_label=_PAYMENT_LABEL,
        )

    # ── Pedidos ─────────────────────────────────────────────────────────────
    async def active_orders(self) -> list[ActiveOrder]:
        self._enter("active_orders")
        return list(self.orders)

    async def place_order(self, store_type: str) -> OrderResult:
        late_error = self._enter("place_order")
        if store_type not in self._carts:
            raise RappiUnavailable("No hay carrito para ese tipo de tienda")
        order = ActiveOrder(
            order_id=5000 + len(self.orders),
            store_name=self._carts[store_type][0].name,
            state="created",
        )
        self.orders.append(order)
        del self._carts[store_type]
        if late_error is not None:
            raise late_error
        return OrderResult(order_id=order.order_id, message="Pedido de ejemplo creado")
