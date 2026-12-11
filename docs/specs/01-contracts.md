# 01. Contratos compartidos

Se implementa primero y se congela. Los demás módulos dependen solo de este, no entre sí.

## Modelos (Pydantic, `app/domain/models.py`)

Dinero en enteros COP. Cantidades en unidad base: `g`, `ml` o `unit`.

| Modelo | Campos |
|---|---|
| `Ingredient` | `id`, `name`, `quantity`, `unit`, `optional`, `search_query`, `owned` |
| `Recipe` | `title`, `servings`, `ingredients`, `budget` (opcional) |
| `Product` | `product_id`, `name`, `price`, `presentation`, `sale_type`, `in_stock` |
| `StoreResult` | `store_id`, `store_type`, `name`, `delivery_now`, `products` |
| `Match` | `ingredient_id`, `product`, `units`, `kind` (`exact` o `substitute`), `reason`, `needs_review`, `alternatives` (otros `Match` ya validados) |
| `StorePlan` | `store`, `matches`, `missing`, `estimated_subtotal` |
| `Receipt` | `store_id`, `store_type`, `lines`, `subtotal`, `delivery`, `service_fee`, `tip`, `discount`, `total`, `eta_minutes`, `address_id`, `payment_label` |
| `Approval` | `receipt_hash`, `created_at`, `expires_at`, `used` |
| `Clarification` | `question` |
| `StoreMatches` | `store`, `matches` (entrada del optimizador) |
| `CartLine`, `ReceiptLine` | líneas del carrito y del recibo |
| `Address`, `ActiveOrder`, `OrderResult` | datos que devuelve Rappi |
| `TextPart`, `ImagePart` | entrada al modelo de lenguaje |

También hay un puerto `Tracer` para las trazas. `ScriptedLLM` vive en la base (`app/llm/scripted.py`) porque lo usan los specs 03 y 04. El código de `app/domain/` es la referencia exacta de las firmas.

## Puertos (`app/domain/ports.py`)

```python
class RappiGateway(Protocol):
    async def active_address(self) -> Address: ...
    async def preferences(self) -> dict[str, list[str]]: ...
    async def search_market(
        self, query: str, address: Address, store_id: int | None = None
    ) -> list[StoreResult]: ...
    async def create_cart(
        self, store: StoreResult, lines: list[CartLine], address_id: int
    ) -> None: ...
    async def view_cart(self, store_type: str) -> Receipt: ...
    async def active_orders(self) -> list[ActiveOrder]: ...
    async def place_order(self, store_type: str) -> OrderResult: ...


class LLMClient(Protocol):
    async def structured(
        self, system: str, content: list[Part], schema: type[BaseModel]
    ) -> BaseModel: ...
```

## Errores (`app/domain/errors.py`)

`RappiUnavailable` (con `RappiRateLimited` y `PaymentOutcomeUnknown`), `RappiAuthRequired`, `PaymentError(code, url)`, `LLMUnavailable`, `LLMInvalidOutput`, `ApprovalInvalid(reason)`.

## Aceptación
- Los modelos rechazan cantidades o precios negativos y unidades desconocidas.
- `app/domain` no importa nada de red, disco ni frameworks.

## Límite de consultas

Rappi responde 429 (`TOOLCALL_RATE_LIMIT`) ante ráfagas. El gateway permite 20 búsquedas por minuto y, si aun así lo rechazan, espera lo que indique `Retry-After` antes de repetir la lectura.
