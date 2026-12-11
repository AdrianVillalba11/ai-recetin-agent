"""La validación se reparte en lotes simultáneos (spec 04)."""

import json
from collections.abc import Sequence

from app.domain.models import Ingredient, Part, Product, StoreResult, TextPart, Unit
from app.domain.ports import SchemaT
from app.matching.matcher import INGREDIENTS_PER_CALL, Matcher


class AcceptAll:
    def __init__(self) -> None:
        self.sizes: list[int] = []

    async def structured(
        self, system: str, content: Sequence[Part], schema: type[SchemaT]
    ) -> SchemaT:
        part = content[0]
        assert isinstance(part, TextPart)
        items = json.loads(part.text)["ingredientes"]
        self.sizes.append(len(items))
        verdicts = [{"key": c["key"], "verdict": "exact"} for i in items for c in i["candidatos"]]
        return schema.model_validate({"verdicts": verdicts})


async def test_cada_lote_conserva_sus_propias_claves() -> None:
    ingredients = [
        Ingredient(id=f"i{n}", name=f"n{n}", quantity=1, unit=Unit.UNIT, search_query=f"n{n}")
        for n in range(12)
    ]
    results = {
        i.id: [
            StoreResult(
                store_id=1,
                store_type="hiper",
                name="T",
                products=(Product(product_id=f"p-{i.id}", name=f"p-{i.id}", price=100),),
            )
        ]
        for i in ingredients
    }
    llm = AcceptAll()
    report = await Matcher(llm).match(ingredients, results)
    assert max(llm.sizes) <= INGREDIENTS_PER_CALL and len(llm.sizes) == 3
    matches = report.store_matches[0].matches
    assert [m.product.product_id for m in matches] == [f"p-{i.id}" for i in ingredients]
