"""La pantalla en un navegador de verdad, con Rappi y los modelos simulados.

Se salta si Playwright no está instalado:
uv run --with playwright pytest tests/ui
"""

import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from tests.api.test_flow_end_to_end import RECIPE, build

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect


shop: list[Any] = [None]  # el Rappi simulado de la prueba en curso


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    client, gateway = build(tmp_path, recipe=RECIPE | {"budget": 20000})
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(client.app, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    shop[0] = gateway
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def test_de_la_receta_al_pago_simulado_y_vuelta_a_empezar(url: str) -> None:
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch()
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        expect(page.locator("#address")).to_be_visible()

        # ── Foto: se marca al cargarla y se puede quitar ────────────────────
        photo = {"name": "plato.jpg", "mimeType": "image/jpeg", "buffer": b"\xff\xd8\xff"}
        page.set_input_files("#photo", files=[photo])
        expect(page.locator("label.file")).to_have_class("file has-file")
        page.click("#clear-photo")
        expect(page.locator("label.file")).to_have_class("file")

        # ── Receta y edición ────────────────────────────────────────────────
        page.click("[data-example] >> nth=0")
        page.click("#read")
        expect(page.locator("#ingredients li")).to_have_count(3)
        page.fill("#servings-input", "12")
        page.press("#servings-input", "Tab")
        expect(page.locator(".amount").first).to_have_value("800")

        # ── Buscar, armar el carrito y aprobar por encima del presupuesto ───
        page.click("#search")
        expect(page.locator(".store").first).to_contain_text("ingredientes")
        # ── Algo se agotó: se nombra, se marca y se puede arreglar ──────────
        chosen = page.request.get(url + "/api/state").json()["plans"][0]
        gone = chosen["parts"][0]["matches"][0]["product"]["product_id"]
        shop[0].out_of_stock.add(gone)
        page.click("#cart")
        expect(page.locator("#receipts li.sold-out")).to_have_count(1)
        expect(page.locator("button.approve")).to_have_count(0)
        page.get_by_role("button", name="Cambiar o quitar lo agotado").click()
        expect(page.locator("#receipts li.sold-out")).to_have_count(0)

        approve = page.locator("button.approve")
        expect(approve).to_be_disabled()
        page.check("#accept-over")
        approve.click()
        page.get_by_role("button", name="Pagar").click()
        expect(page.locator(".success")).to_contain_text("demostración")

        # ── Empezar de nuevo ────────────────────────────────────────────────
        page.click("#reset")
        expect(page.locator("#ingredients-card")).to_be_hidden()
        expect(page.locator("#receipt-card")).to_be_hidden()
        assert not errors
        browser.close()
