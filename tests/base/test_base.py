"""Pruebas de la base: configuración segura, modelo guionado y estado del servicio."""

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.config import Settings
from app.domain.errors import LLMInvalidOutput
from app.domain.models import TextPart
from app.llm.scripted import ScriptedLLM
from app.main import create_app


def make_settings(**values: str) -> Settings:
    # _env_file=None: las pruebas no leen el .env real.
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


# ── Ante la duda, no se cobra ───────────────────────────────────────────────
@pytest.mark.parametrize("value", ["true", "1", "no", "", "fals", "TRUE"])
def test_demo_sigue_activa_salvo_false_explicito(value: str) -> None:
    assert make_settings(demo_mode=value).demo_mode is True


def test_demo_se_apaga_solo_con_false() -> None:
    assert make_settings(demo_mode=" False ").demo_mode is False


def test_la_clave_no_aparece_al_imprimir() -> None:
    assert "secreto" not in repr(make_settings(anthropic_api_key="secreto"))


# ── Modelo guionado ─────────────────────────────────────────────────────────
class Answer(BaseModel):
    ok: bool


async def test_guion_valida_contra_el_esquema() -> None:
    llm = ScriptedLLM({"ok": True}, {"otro": 1})
    assert (await llm.structured("s", [TextPart(text="a")], Answer)).ok
    with pytest.raises(LLMInvalidOutput):
        await llm.structured("s", [TextPart(text="b")], Answer)


# ── Servicio ────────────────────────────────────────────────────────────────
def test_health() -> None:
    client = TestClient(create_app(make_settings()), base_url="http://localhost")
    assert client.get("/health").json() == {"status": "ok", "demo_mode": True}
