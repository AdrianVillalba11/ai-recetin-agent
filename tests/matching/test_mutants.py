"""Defensas del validador que el mutation testing encontró sin prueba (spec 04)."""

import json
from collections.abc import Sequence
from typing import Any

import pytest

from app.domain.errors import LLMUnavailable
from app.domain.models import Part, TextPart, Unit
from app.domain.ports import SchemaT
from app.llm.scripted import ScriptedLLM
from app.matching.matcher import Matcher
from app.matching.packs import parse_presentation
from tests.matching.test_matcher import JudgeByName, chosen, ingredient, product, sent, store


# Falla los primeros `failures` lotes y en los demás propone otra búsqueda.
class Flaky:
    def __init__(self, failures: int) -> None:
        self.failures = failures

    async def structured(
        self, system: str, content: Sequence[Part], schema: type[SchemaT]
    ) -> SchemaT:
        part = content[0]
        assert isinstance(part, TextPart)
        if self.failures:
            self.failures -= 1
            raise LLMUnavailable("caído")
        items = json.loads(part.text)["ingredientes"]
        retries = [{"ingredient_id": i["id"], "query": "otra cosa"} for i in items]
        return schema.model_validate({"verdicts": [], "retry_queries": retries})


def many(count: int) -> tuple[list[Any], dict[str, list[Any]]]:
    wanted = [ingredient(f"i{n}") for n in range(count)]
    return wanted, {i.id: [] for i in wanted}


# ── Lotes ───────────────────────────────────────────────────────────────────
async def test_con_dos_lotes_caidos_se_anotan_todos_y_el_tercero_sigue() -> None:
    wanted, results = many(12)
    report = await Matcher(Flaky(2)).match(wanted, results)
    assert report.failed == tuple(f"i{n}" for n in range(10))
    assert set(report.retry_queries) == {"i10", "i11"}


async def test_se_juntan_las_busquedas_alternativas_de_todos_los_lotes() -> None:
    wanted, results = many(12)
    report = await Matcher(Flaky(0)).match(wanted, results)
    assert len(report.retry_queries) == 12


# ── Qué se le envía al modelo ───────────────────────────────────────────────
async def test_el_lote_lleva_nombres_busqueda_y_presentacion_tal_cual() -> None:
    llm = JudgeByName({})
    await Matcher(llm).match(
        [ingredient("limón")], {"limón": [store(1, product("p1", "Limón", presentation=None))]}
    )
    (item,) = sent(llm)
    assert (item["nombre"], item["busqueda"]) == ("limón", "limón")
    assert item["candidatos"] == [{"key": "c1", "nombre": "Limón", "presentacion": ""}]
    part = llm.calls[0][1][0]
    assert isinstance(part, TextPart) and "Limón" in part.text


async def test_mismo_nombre_con_otra_presentacion_es_otro_producto() -> None:
    llm = JudgeByName({})
    small = product("p1", "Queso", presentation="250 g")
    big = product("p2", "Queso", presentation="500 g")
    await Matcher(llm).match([ingredient()], {"queso": [store(1, small, big)]})
    assert len(sent(llm)[0]["candidatos"]) == 2


# ── Tiendas ─────────────────────────────────────────────────────────────────
async def test_un_agotado_no_tapa_los_productos_que_siguen() -> None:
    sold_out = product("p1", "A", in_stock=False)
    report = await Matcher(JudgeByName({"B": "exact"})).match(
        [ingredient()], {"queso": [store(1, sold_out, product("p2", "B"))]}
    )
    assert chosen(report) == {"queso": "p2"}


async def test_un_repetido_no_tapa_los_productos_que_siguen() -> None:
    first = product("p1", "A")
    report = await Matcher(JudgeByName({"B": "exact"})).match(
        [ingredient()], {"queso": [store(1, first, first, product("p2", "B"))]}
    )
    assert chosen(report) == {"queso": "p2"}


async def test_la_entrega_inmediata_se_conserva_si_la_tienda_llega_dos_veces() -> None:
    first = store(1, product("p1", "A"), delivery_now=True)
    second = store(1, product("p2", "B"))
    report = await Matcher(JudgeByName({})).match([ingredient()], {"queso": [first, second]})
    assert report.store_matches[0].store.delivery_now


# ── Veredictos contradictorios: gana el más estricto ────────────────────────
@pytest.mark.parametrize(
    ("verdicts", "expected"),
    [
        (["exact", "substitute"], "substitute"),
        (["substitute", "exact"], "substitute"),
        (["substitute", "substitute"], "substitute"),
        (["substitute", "reject"], None),
    ],
)
async def test_gana_el_veredicto_mas_estricto(verdicts: list[str], expected: str | None) -> None:
    answers = [{"key": "inventada", "verdict": "exact"}]
    answers += [{"key": "c1", "verdict": v, "reason": str(n)} for n, v in enumerate(verdicts)]
    llm = ScriptedLLM({"verdicts": answers})
    report = await Matcher(llm).match([ingredient()], {"queso": [store(1, product("p1", "A"))]})
    matches = report.store_matches[0].matches
    assert [m.kind.value for m in matches] == ([expected] if expected else [])
    if verdicts == ["substitute", "substitute"]:
        assert matches[0].reason == "0"


# ── Paquetes y aviso de revisión ────────────────────────────────────────────
async def only_match(presentation: str | None, name: str, reason: str = "") -> Any:
    llm = ScriptedLLM({"verdicts": [{"key": "c1", "verdict": "exact", "reason": reason}]})
    item = product("p1", name, presentation=presentation)
    report = await Matcher(llm).match([ingredient()], {"queso": [store(1, item)]})
    return report.store_matches[0].matches[0]


async def test_sin_presentacion_se_lee_el_peso_del_nombre() -> None:
    match = await only_match(None, "Mozzarella 450 g")
    assert (match.units, match.needs_review, match.reason) == (2, False, "")


async def test_gramos_contra_mililitros_no_se_dividen() -> None:
    match = await only_match("200 ml", "Crema")
    assert (match.units, match.needs_review, match.reason) == (1, True, "Revisa la cantidad")


async def test_el_aviso_se_agrega_sin_perder_el_motivo() -> None:
    match = await only_match(None, "Queso", reason=".marca X.")
    assert match.reason == ".marca X. Revisa la cantidad"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.500 L", (1500, Unit.MILLILITER)),
        ("1.5 g", (1.5, Unit.GRAM)),
        ("0 und 500 g", (500, Unit.GRAM)),
        ("0 g 500 g", (500, Unit.GRAM)),
    ],
)
def test_lecturas_limite_de_la_presentacion(text: str, expected: tuple[float, Unit]) -> None:
    assert parse_presentation(text) == expected
