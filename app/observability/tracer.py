"""Trazas en un archivo JSONL, una línea por paso (spec 08)."""

import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.domain.ports import Tracer

logger = logging.getLogger(__name__)

# Solo estos detalles se guardan: así una dirección, tarjeta o token no puede
# colarse en el log por descuido de quien llame.
_ALLOWED = frozenset(
    {"result", "status", "input_tokens", "output_tokens", "cache_read_tokens",
     "cache_write_tokens", "cost_usd", "count", "session"}
)  # fmt: skip


class JsonlTracer:
    def __init__(self, path: Path = Path("out/log.jsonl")) -> None:
        self._path = path
        self.cost_usd = 0.0  # acumulado desde que arrancó el servicio
        self.llm_calls = 0

    # ── Registrar un paso ───────────────────────────────────────────────────
    def record(
        self, stage: str, name: str, duration_ms: float, ok: bool, **details: str | int | float
    ) -> None:
        if stage == "llm":
            self.llm_calls += 1
            self.cost_usd += float(details.get("cost_usd", 0))
        entry = {
            "at": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "stage": stage,
            "name": name,
            "ms": round(duration_ms, 1),
            "ok": ok,
            **{key: value for key, value in details.items() if key in _ALLOWED},
        }
        # Si el disco falla, la app sigue: una traza no vale romper una compra.
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(entry) + "\n")
        except OSError:
            logger.warning("No se pudo escribir la traza")


# ── Medir las llamadas a Rappi ──────────────────────────────────────────────
# Envuelve el llamador de tools: registra nombre, duración y resultado, nunca
# los argumentos ni la respuesta.
def traced_calls(
    call: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]], tracer: Tracer
) -> Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]:
    async def wrapper(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        started = time.perf_counter()
        ok = False
        try:
            response = await call(name, arguments)
            ok = True
            return response
        finally:
            tracer.record("rappi", name, (time.perf_counter() - started) * 1000, ok)

    return wrapper
