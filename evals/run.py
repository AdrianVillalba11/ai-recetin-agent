"""Evalúa los dos modelos reales con los casos etiquetados de esta carpeta.

Gasta saldo de la API (centavos por pasada). No toca Rappi: los productos son
los del archivo. Uso: python -m evals.run [repeticiones]
"""

import asyncio
import json
import sys
import unicodedata
from pathlib import Path
from typing import Any

from app.config import Settings
from app.domain.errors import AppError
from app.domain.models import Clarification, Ingredient, Product, Recipe, StoreResult, Unit
from app.llm.claude import ClaudeLLM
from app.matching.matcher import Matcher
from app.observability.tracer import JsonlTracer
from app.recipes.interpreter import RecipeInterpreter

HERE = Path(__file__).parent
# Umbrales de la spec 08.
MIN_RECALL = 0.90
MIN_PRECISION = 0.95


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


def _load(name: str) -> list[dict[str, Any]]:
    lines = (HERE / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


# ── Recetas ─────────────────────────────────────────────────────────────────
def grade_recipe(
    case: dict[str, Any], result: Recipe | Clarification
) -> tuple[list[str], int, int]:
    """Devuelve las fallas del caso y los ingredientes esperados encontrados."""
    expected = case.get("must", [])
    if case["kind"] == "clarification":
        ok = isinstance(result, Clarification)
        return ([] if ok else ["debía pedir aclaración"]), 0, 0
    if not isinstance(result, Recipe):
        return [f"pidió aclaración: {result.question}"], 0, len(expected)

    names = [_plain(i.name) for i in result.ingredients]
    failures = []
    # "a|b" significa que cualquiera de las dos palabras sirve.
    missing = [w for w in expected if not any(a in n for a in w.split("|") for n in names)]
    if missing:
        failures.append(f"faltan {missing}")
    bad = [n for n in names if any(word in n for word in case.get("forbid", []))]
    if bad:
        failures.append(f"incluyó lo prohibido {bad}")
    if case["servings"] is None:
        if not result.servings_assumed:
            failures.append("no marcó las porciones como asumidas")
    elif result.servings != case["servings"]:
        failures.append(f"porciones {result.servings}")
    if "budget" in case or result.budget is not None:
        if result.budget != case.get("budget"):
            failures.append(f"presupuesto {result.budget}")
    for word, (low, high) in case.get("quantities", {}).items():
        found = [i.quantity for i in result.ingredients if word in _plain(i.name)]
        if not found or not low <= found[0] <= high:
            failures.append(f"cantidad de {word}: {found}")
    return failures, len(expected) - len(missing), len(expected)


async def run_recipes(interpreter: RecipeInterpreter) -> dict[str, Any]:
    found = total = 0
    cases = []
    for case in _load("recipes.jsonl"):
        try:
            failures, hit, wanted = grade_recipe(case, await interpreter.interpret(case["text"]))
        except AppError as error:
            failures, hit, wanted = [type(error).__name__], 0, len(case.get("must", []))
        found, total = found + hit, total + wanted
        cases.append((case["id"], case.get("adversarial", False), failures))
    return {"recall": found / total, "cases": cases}


# ── Validador de productos ──────────────────────────────────────────────────
# Cada producto va en una "tienda" propia: así se sabe si fue aceptado.
async def run_matching(matcher: Matcher) -> dict[str, Any]:
    rows = _load("matching.jsonl")
    ingredients: dict[str, Ingredient] = {}
    results: dict[str, list[StoreResult]] = {}
    for number, row in enumerate(rows):
        key = row["ingredient"]
        ingredients.setdefault(
            key,
            Ingredient(
                id=f"ing-{len(ingredients) + 1}",
                name=key,
                quantity=row["quantity"],
                unit=Unit(row["unit"]),
                search_query=key,
            ),
        )
        product = Product(
            product_id=str(number),
            name=row["product"],
            price=1000,
            presentation=row["presentation"],
        )
        store = StoreResult(
            store_id=number, store_type="hiper", name=f"T{number}", products=(product,)
        )
        results.setdefault(ingredients[key].id, []).append(store)

    report = await matcher.match(list(ingredients.values()), results)
    accepted = {m.product.product_id for s in report.store_matches for m in s.matches}
    wrong = [r["product"] for n, r in enumerate(rows) if str(n) in accepted and not r["accept"]]
    lost = [r["product"] for n, r in enumerate(rows) if str(n) not in accepted and r["accept"]]
    good = sum(r["accept"] for r in rows)
    hits = good - len(lost)
    return {
        "pairs": len(rows),
        "precision": hits / len(accepted) if accepted else 0.0,
        "recall": hits / good,
        "accepted_wrong": wrong,
        "rejected_right": lost,
        "adversarial_wrong": [
            r["product"]
            for n, r in enumerate(rows)
            if r.get("adversarial") and (str(n) in accepted) != r["accept"]
        ],
    }


# ── Ejecución ───────────────────────────────────────────────────────────────
async def main(repeats: int) -> int:
    settings = Settings()
    key = settings.anthropic_api_key.get_secret_value()
    tracer = JsonlTracer(Path("out/evals.jsonl"))
    interpreter = RecipeInterpreter(ClaudeLLM(key, settings.model_recipe, tracer))
    matcher = Matcher(ClaudeLLM(key, settings.model_matching, tracer))

    passed = True
    for turn in range(1, repeats + 1):
        recipes = await run_recipes(interpreter)
        matching = await run_matching(matcher)
        clean = [c for c in recipes["cases"] if not c[2]]
        adversarial = [c for c in recipes["cases"] if c[1]]
        print(f"\n== Pasada {turn}")
        print(
            f"Recetas: {len(clean)}/{len(recipes['cases'])} casos, "
            f"recall {recipes['recall']:.2f}, adversariales "
            f"{sum(not c[2] for c in adversarial)}/{len(adversarial)}"
        )
        for name, _, failures in recipes["cases"]:
            if failures:
                print(f"  - {name}: {'; '.join(failures)}")
        print(
            f"Validador: {matching['pairs']} pares, precisión {matching['precision']:.2f}, "
            f"recall {matching['recall']:.2f}, "
            f"fallas adversariales {len(matching['adversarial_wrong'])}"
        )
        for label in ("accepted_wrong", "rejected_right"):
            if matching[label]:
                print(f"  {label}: {matching[label]}")
        passed &= (
            recipes["recall"] >= MIN_RECALL
            and all(not c[2] for c in adversarial)
            and matching["precision"] >= MIN_PRECISION
            and not matching["adversarial_wrong"]
        )
    print(f"\nCosto: US$ {tracer.cost_usd:.4f} en {tracer.llm_calls} llamadas")
    print("RESULTADO:", "CUMPLE" if passed else "NO CUMPLE")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 1)))
