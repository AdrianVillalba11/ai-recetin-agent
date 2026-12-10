"""Pruebas del adaptador de Claude con un cliente falso: sin red y sin gastar tokens."""

import asyncio
import base64
import json
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest
from pydantic import BaseModel

from app.domain.errors import LLMInvalidOutput, LLMUnavailable
from app.domain.models import ImagePart, TextPart
from app.llm.claude import ClaudeLLM

SONNET = "claude-sonnet-5-5"
HAIKU = "claude-haiku-5-5"


# ── Esquema de ejemplo, con una restricción que la API no sabe imponer ──────
class Answer(BaseModel):
    word: str
    count: int


# ── Dobles: respuesta, cliente del SDK y trazas ─────────────────────────────
def usage(input_tokens: int = 1000, output_tokens: int = 100, **extra: Any) -> SimpleNamespace:
    fields: dict[str, Any] = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "iterations": None,
    }
    return SimpleNamespace(**(fields | extra))


def reply(
    text: str = '{"word": "hola", "count": 2}', stop: str = "end_turn", **extra: Any
) -> SimpleNamespace:
    # Como en la API real, la respuesta puede empezar con un bloque de razonamiento.
    content = [
        SimpleNamespace(type="thinking", thinking=""),
        SimpleNamespace(type="text", text=text),
    ]
    fields: dict[str, Any] = {
        "content": content,
        "stop_reason": stop,
        "usage": usage(),
        "model": SONNET,
    }
    return SimpleNamespace(**(fields | extra))


class FakeSDK:
    def __init__(self, *responses: Any, delay: float = 0) -> None:
        self.responses = list(responses)
        self.delay = delay
        self.requests: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **params: Any) -> Any:
        self.requests.append(params)
        await asyncio.sleep(self.delay)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeTracer:
    def __init__(self) -> None:
        self.records: list[tuple[str, str, float, bool, dict[str, Any]]] = []

    def record(
        self, stage: str, name: str, duration_ms: float, ok: bool, **details: str | int | float
    ) -> None:
        self.records.append((stage, name, duration_ms, ok, dict(details)))


async def ask(llm: ClaudeLLM) -> Answer:
    return await llm.structured("instrucciones", [TextPart(text="dato secreto")], Answer)


# ── Petición ────────────────────────────────────────────────────────────────
async def test_returns_validated_object() -> None:
    sdk = FakeSDK(reply())
    result = await ask(ClaudeLLM("clave", SONNET, client=sdk))
    assert result == Answer(word="hola", count=2)


async def test_request_uses_structured_output_without_rejected_parameters() -> None:
    sdk = FakeSDK(reply())
    await ask(ClaudeLLM("clave", SONNET, client=sdk))
    request = sdk.requests[0]
    assert request["model"] == SONNET
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert request["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert request["output_config"]["effort"] == "low"
    assert request["system"][0]["text"] == "instrucciones"
    assert request["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "dato secreto"}]}
    ]
    for forbidden in ("temperature", "top_p", "top_k", "tool_choice", "tools", "thinking"):
        assert forbidden not in request


async def test_sonnet_requests_server_side_fallback() -> None:
    sdk = FakeSDK(reply())
    await ask(ClaudeLLM("clave", SONNET, client=sdk))
    assert sdk.requests[0]["fallbacks"] == "default"
    assert sdk.requests[0]["betas"] == ["server-side-fallback-2026-07-01"]


async def test_haiku_has_no_fallback() -> None:
    sdk = FakeSDK(reply(model=HAIKU))
    await ask(ClaudeLLM("clave", HAIKU, client=sdk))
    assert "fallbacks" not in sdk.requests[0]
    assert "betas" not in sdk.requests[0]


async def test_image_is_sent_as_base64() -> None:
    sdk = FakeSDK(reply())
    llm = ClaudeLLM("clave", SONNET, client=sdk)
    await llm.structured("s", [ImagePart(data=b"abc", media_type="image/png")], Answer)
    assert sdk.requests[0]["messages"][0]["content"] == [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": base64.b64encode(b"abc").decode(),
            },
        }
    ]


async def test_reads_only_text_after_a_fallback_block() -> None:
    content = [
        SimpleNamespace(type="text", text='{"word": "a medi'),
        SimpleNamespace(type="fallback"),
        SimpleNamespace(type="text", text='{"word": "b", "count": 1}'),
    ]
    sdk = FakeSDK(reply(content=content))
    assert (await ask(ClaudeLLM("clave", SONNET, client=sdk))).word == "b"


# ── Salidas inválidas ───────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "bad",
    [
        reply("no es json"),
        reply('{"word": "x"}'),
        reply('{"word": "x", "cou', stop="max_tokens"),
        reply(content=[]),
    ],
)
async def test_invalid_output_is_retried_once(bad: SimpleNamespace) -> None:
    sdk = FakeSDK(bad, reply())
    assert (await ask(ClaudeLLM("clave", SONNET, client=sdk))).word == "hola"
    assert len(sdk.requests) == 2


async def test_invalid_output_twice_fails() -> None:
    sdk = FakeSDK(reply("{}"), reply("{}"), reply())
    with pytest.raises(LLMInvalidOutput):
        await ask(ClaudeLLM("clave", SONNET, client=sdk))
    assert len(sdk.requests) == 2


async def test_refusal_is_not_retried() -> None:
    sdk = FakeSDK(reply(content=[], stop="refusal"), reply())
    with pytest.raises(LLMInvalidOutput):
        await ask(ClaudeLLM("clave", SONNET, client=sdk))
    assert len(sdk.requests) == 1


# ── Fallas del proveedor ────────────────────────────────────────────────────
async def test_slow_provider_raises_unavailable() -> None:
    sdk = FakeSDK(reply(), delay=1)
    with pytest.raises(LLMUnavailable):
        await ask(ClaudeLLM("clave", SONNET, client=sdk, timeout=0.01))


def test_default_timeout_is_thirty_seconds() -> None:
    llm = ClaudeLLM("clave", SONNET)
    assert llm.timeout == 30.0
    assert llm._client.timeout == 30.0


_REQUEST = httpx2.Request("POST", "https://example.test")


@pytest.mark.parametrize(
    "error",
    [
        anthropic.APITimeoutError(request=_REQUEST),
        anthropic.APIConnectionError(request=_REQUEST),
        anthropic.InternalServerError(
            "x", response=httpx2.Response(500, request=_REQUEST), body=None
        ),
        anthropic.AuthenticationError(
            "x", response=httpx2.Response(401, request=_REQUEST), body=None
        ),
        json.JSONDecodeError("x", "", 0),
    ],
)
async def test_provider_errors_raise_unavailable(error: Exception) -> None:
    sdk = FakeSDK(error)
    with pytest.raises(LLMUnavailable):
        await ask(ClaudeLLM("clave", SONNET, client=sdk))


# ── Trazas: tokens, costo y duración, nunca contenido ───────────────────────
async def test_records_tokens_cost_and_latency() -> None:
    tracer = FakeTracer()
    await ask(ClaudeLLM("clave", SONNET, tracer, client=FakeSDK(reply())))
    stage, name, duration, ok, details = tracer.records[0]
    assert (stage, name, ok) == ("llm", SONNET, True)
    assert duration >= 0
    assert details["input_tokens"] == 1000
    assert details["output_tokens"] == 100
    assert details["cost_usd"] == pytest.approx(0.003)
    assert "secreto" not in str(tracer.records)
    assert "clave" not in str(tracer.records)
    assert "hola" not in str(tracer.records)


async def test_cost_includes_cache_tokens() -> None:
    tracer = FakeTracer()
    response = reply(
        model=HAIKU,
        usage=usage(1000, 100, cache_creation_input_tokens=1000, cache_read_input_tokens=1000),
    )
    await ask(ClaudeLLM("clave", HAIKU, tracer, client=FakeSDK(response)))
    details = tracer.records[0][4]
    # 1000 de entrada + 1250 de escritura + 100 de lectura a 0,10; 100 de salida a 0,50.
    assert details["cost_usd"] == pytest.approx((2350 * 0.10 + 100 * 0.50) / 1_000_000)


async def test_cost_adds_every_fallback_attempt() -> None:
    tracer = FakeTracer()
    iterations = [
        usage(1000, 0, model=SONNET, type="message"),
        usage(1000, 100, model="claude-sonnet-5", type="fallback_message"),
    ]
    response = reply(usage=usage(1000, 100, iterations=iterations))
    await ask(ClaudeLLM("clave", SONNET, tracer, client=FakeSDK(response)))
    details = tracer.records[0][4]
    assert details["input_tokens"] == 2000
    assert details["cost_usd"] == pytest.approx(0.005)


async def test_each_attempt_is_recorded_including_failures() -> None:
    tracer = FakeTracer()
    sdk = FakeSDK(reply("{}"), anthropic.APIConnectionError(request=_REQUEST))
    with pytest.raises(LLMUnavailable):
        await ask(ClaudeLLM("clave", SONNET, tracer, client=sdk))
    assert [(r[3], r[4]["result"]) for r in tracer.records] == [
        (False, "invalid_output"),
        (False, "api_error"),
    ]
