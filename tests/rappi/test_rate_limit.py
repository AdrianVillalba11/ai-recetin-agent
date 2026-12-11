"""Rappi limita las consultas: el gateway frena antes y espera si lo rechazan."""

from typing import Any

from app.domain.errors import RappiRateLimited
from app.domain.models import Address
from app.rappi.gateway import SEARCHES_PER_WINDOW, McpRappiGateway

ADDRESS = Address(id=1, label="x", lat=4.6, lng=-74.0)
EMPTY = {"status": "no_results"}


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.waits: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


async def test_frena_antes_de_superar_el_tope() -> None:
    clock = Clock()

    async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return EMPTY

    gateway = McpRappiGateway(call, sleep=clock.sleep, clock=clock)
    for _ in range(SEARCHES_PER_WINDOW):
        await gateway.search_market("leche", ADDRESS)
    assert clock.waits == []
    await gateway.search_market("leche", ADDRESS)
    assert clock.waits == [60.0]


async def test_ante_un_429_espera_lo_que_rappi_pide() -> None:
    clock = Clock()
    answers: list[Any] = [RappiRateLimited(35), EMPTY]

    async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    gateway = McpRappiGateway(call, sleep=clock.sleep, clock=clock)
    assert await gateway.search_market("leche", ADDRESS) == []
    assert clock.waits == [35]
