"""Modelo guionado para pruebas: responde lo que se le programa y no gasta tokens.

Está en la base porque lo usan varios módulos (recetas y validador).
"""

from collections.abc import Sequence
from typing import Any

from pydantic import ValidationError

from app.domain.errors import LLMInvalidOutput
from app.domain.models import Part
from app.domain.ports import SchemaT


class ScriptedLLM:
    def __init__(self, *responses: dict[str, Any] | Exception) -> None:
        # ── Guion: respuestas en orden, una por llamada ─────────────────────
        self._responses = list(responses)
        # Lo que recibió cada llamada, para poder revisarlo en las pruebas.
        self.calls: list[tuple[str, tuple[Part, ...]]] = []

    async def structured(
        self, system: str, content: Sequence[Part], schema: type[SchemaT]
    ) -> SchemaT:
        self.calls.append((system, tuple(content)))
        if not self._responses:
            raise AssertionError("ScriptedLLM no tiene más respuestas programadas")

        # ── Simular fallas del proveedor ────────────────────────────────────
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response

        # ── Validar igual que lo haría el cliente real ──────────────────────
        try:
            return schema.model_validate(response)
        except ValidationError as error:
            raise LLMInvalidOutput(str(error)) from error
