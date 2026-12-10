"""Cliente de la API de Claude detrás del puerto `LLMClient` (spec 03).

Oculta el proveedor: quien lo usa solo entrega instrucciones, contenido y esquema,
y recibe un objeto validado o un error propio de la aplicación.
"""

import asyncio
import base64
import json
import time
from collections.abc import Sequence
from typing import Any

import anthropic
from pydantic import ValidationError

from app.domain.errors import LLMInvalidOutput, LLMUnavailable
from app.domain.models import ImagePart, Part
from app.domain.ports import SchemaT, Tracer

# ── Respaldo ante negativas ─────────────────────────────────────────────────
# Solo Sonnet 5.5 lo admite aquí: la API vuelve a intentar con otro modelo en la
# misma llamada. Haiku 5.5 no tiene respaldo y no debe recibir el parámetro.
_FALLBACK_MODELS = frozenset({"claude-sonnet-5-5"})
_FALLBACK_BETA = "server-side-fallback-2026-07-01"

# ── Precios en USD por millón de tokens: entrada, salida y lectura de caché ─
# Son para estimar el costo en las trazas, no para facturar.
_PRICES: dict[str, tuple[float, float, float]] = {
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-sonnet-5": (2.0, 10.0, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
# Haiku 5.5 cambia de tarifa cuando la petición pasa de 100.000 tokens.
_HAIKU_LONG_PRICES = (0.50, 2.50, 0.05)
_HAIKU_LONG_THRESHOLD = 100_000
# Escribir en la caché cuesta un 25 % más que la entrada normal.
_CACHE_WRITE_FACTOR = 1.25

_ATTEMPTS = 2  # la llamada original y un reintento si la salida no sirve


class ClaudeLLM:
    def __init__(
        self,
        api_key: str,
        model: str,
        tracer: Tracer | None = None,
        *,
        client: Any = None,
        timeout: float = 30.0,
        max_tokens: int = 8000,
        effort: str | None = "low",
    ) -> None:
        # ── Configuración ───────────────────────────────────────────────────
        # `max_tokens` incluye el razonamiento del modelo, por eso va holgado.
        # `effort` bajo: extraer datos no necesita pensar mucho y así responde antes.
        self.model = model
        self.timeout = timeout
        self._tracer = tracer
        self._max_tokens = max_tokens
        self._effort = effort
        # ── Cliente del SDK; las pruebas inyectan uno falso ─────────────────
        self._client: Any = client or anthropic.AsyncAnthropic(
            api_key=api_key, timeout=timeout, max_retries=1
        )

    async def structured(
        self, system: str, content: Sequence[Part], schema: type[SchemaT]
    ) -> SchemaT:
        """Devuelve una respuesta ya validada contra `schema`."""
        request = self._build_request(system, content, schema)

        # ── Un reintento solo cuando la salida no sirve ─────────────────────
        # Las fallas del proveedor no se reintentan aquí: ya lo hace el SDK.
        for _ in range(_ATTEMPTS):
            result = await self._attempt(request, schema)
            if result is not None:
                return result
        raise LLMInvalidOutput("La respuesta del modelo no cumple el esquema")

    def _build_request(
        self, system: str, content: Sequence[Part], schema: type[SchemaT]
    ) -> dict[str, Any]:
        # ── Salida estructurada ─────────────────────────────────────────────
        # El SDK adapta el esquema a lo que admite la API (quita mínimos, máximos, etc.);
        # esas restricciones se vuelven a comprobar al validar la respuesta.
        output_config: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)}
        }
        if self._effort is not None:
            output_config["effort"] = self._effort

        # ── Mensaje ─────────────────────────────────────────────────────────
        # Las instrucciones se marcan para la caché del proveedor porque no cambian.
        # No se envían temperatura ni elección forzada de herramienta: estos modelos las rechazan.
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self._max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": [_to_block(part) for part in content]}],
            "output_config": output_config,
        }
        if self.model in _FALLBACK_MODELS:
            request["betas"] = [_FALLBACK_BETA]
            request["fallbacks"] = "default"
        return request

    async def _attempt(self, request: dict[str, Any], schema: type[SchemaT]) -> SchemaT | None:
        """Una llamada. Devuelve None si la salida no sirve y vale la pena reintentar."""
        started = time.perf_counter()

        # ── Llamada con un plazo total ──────────────────────────────────────
        # El plazo del SDK es por intento HTTP; `wait_for` limita también sus reintentos.
        try:
            response = await asyncio.wait_for(
                self._client.beta.messages.create(**request), self.timeout
            )
        except TimeoutError as error:
            self._trace(started, "timeout")
            raise LLMUnavailable("El modelo tardó demasiado en responder") from error
        except (anthropic.AnthropicError, json.JSONDecodeError) as error:
            self._trace(started, "api_error", status=getattr(error, "status_code", 0))
            raise LLMUnavailable("El proveedor del modelo no respondió bien") from error

        # ── Revisar por qué terminó antes de leer el contenido ──────────────
        usage = self._usage_details(response)
        if response.stop_reason == "refusal":
            self._trace(started, "refusal", **usage)
            raise LLMInvalidOutput("El modelo se negó a responder")
        if response.stop_reason == "max_tokens":
            self._trace(started, "max_tokens", **usage)
            return None

        # ── Validar contra el esquema original ──────────────────────────────
        try:
            result = schema.model_validate_json(_answer_text(response.content))
        except ValidationError:
            self._trace(started, "invalid_output", **usage)
            return None
        self._trace(started, "ok", **usage)
        return result

    def _usage_details(self, response: Any) -> dict[str, int | float]:
        """Suma tokens y costo estimado; con respaldo hay un registro por modelo."""
        usage = response.usage
        entries = getattr(usage, "iterations", None) or [usage]
        totals: dict[str, int | float] = {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "cost_usd": 0.0,
        }
        for entry in entries:
            read = entry.cache_read_input_tokens or 0
            write = entry.cache_creation_input_tokens or 0
            model = getattr(entry, "model", None) or response.model
            totals["input_tokens"] += entry.input_tokens
            totals["output_tokens"] += entry.output_tokens
            totals["cache_read_tokens"] += read
            totals["cache_write_tokens"] += write
            totals["cost_usd"] += self._cost(
                str(model), entry.input_tokens, entry.output_tokens, read, write
            )
        return totals

    def _cost(self, model: str, input_tokens: int, output: int, read: int, write: int) -> float:
        # ── Tarifa del modelo; si no se conoce, la del configurado o cero ───
        prices = _PRICES.get(model) or _PRICES.get(self.model) or (0.0, 0.0, 0.0)
        if model == "claude-haiku-5-5" and input_tokens + read + write > _HAIKU_LONG_THRESHOLD:
            prices = _HAIKU_LONG_PRICES
        input_price, output_price, read_price = prices
        total = (
            input_tokens * input_price
            + write * input_price * _CACHE_WRITE_FACTOR
            + read * read_price
            + output * output_price
        )
        return total / 1_000_000

    def _trace(self, started: float, result: str, **details: int | float) -> None:
        # ── Solo cifras y un código de resultado: nunca contenido ni claves ─
        if self._tracer is None:
            return
        duration_ms = (time.perf_counter() - started) * 1000
        self._tracer.record(
            "llm", self.model, duration_ms, result == "ok", result=result, **details
        )


def _to_block(part: Part) -> dict[str, Any]:
    """Convierte una parte propia al formato de bloque de la API."""
    # ── Las imágenes viajan en base64; el resto es texto ────────────────────
    if isinstance(part, ImagePart):
        data = base64.b64encode(part.data).decode("ascii")
        return {
            "type": "image",
            "source": {"type": "base64", "media_type": part.media_type, "data": data},
        }
    return {"type": "text", "text": part.text}


def _answer_text(content: Sequence[Any]) -> str:
    """Junta el texto de la respuesta, leyendo los bloques por tipo."""
    # ── Se ignora el razonamiento; tras un respaldo, lo anterior se descarta ─
    texts: list[str] = []
    for block in content:
        if block.type == "fallback":
            texts.clear()
        elif block.type == "text":
            texts.append(block.text)
    return "".join(texts)
