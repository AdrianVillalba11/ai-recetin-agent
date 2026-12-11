"""Errores propios: cada módulo los lanza y la API los traduce a mensajes claros."""


class AppError(Exception):
    """Base de los errores esperados de la aplicación."""


# ── Rappi ───────────────────────────────────────────────────────────────────
class RappiUnavailable(AppError):
    """Rappi no respondió, tardó demasiado o respondió con otra forma."""


class RappiAuthRequired(AppError):
    """No hay sesión válida: el usuario debe iniciar sesión."""


class RappiRateLimited(RappiUnavailable):
    """Rappi rechazó la consulta por exceso de peticiones; `retry_after` en segundos."""

    def __init__(self, retry_after: float) -> None:
        super().__init__("Rappi pidió esperar antes de seguir consultando")
        self.retry_after = retry_after


class PaymentOutcomeUnknown(RappiUnavailable):
    """Se pidió el cobro y no se sabe si el pedido se hizo: no se debe repetir."""


class PaymentError(AppError):
    """El pedido NO se hizo. `code` es el de Rappi y `url` la salida para el usuario."""

    def __init__(self, code: str, url: str | None = None, amount: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.url = url
        self.amount = amount  # deuda pendiente, solo con "user_has_debt"


# ── Modelo de lenguaje ──────────────────────────────────────────────────────
class LLMUnavailable(AppError):
    """El proveedor falló o se agotó el tiempo."""


class LLMInvalidOutput(AppError):
    """La respuesta no cumple el esquema, incluso tras reintentar."""


# ── Control de pago ─────────────────────────────────────────────────────────
class ApprovalInvalid(AppError):
    """La aprobación no sirve: no existe, venció, ya se usó o el recibo cambió."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
