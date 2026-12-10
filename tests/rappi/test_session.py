"""Pruebas de la sesión real (OAuth + MCP) contra un servidor simulado en memoria.

Se usa el transporte falso de httpx2: pasa por el SDK real, pero sin red.
"""

import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from app.domain.errors import RappiAuthRequired, RappiUnavailable
from app.rappi.session import FileTokenStorage, RappiSession

BASE = "https://mcp.rappi.com"
ACCESS = "acceso-super-secreto-1"
REFRESH = "renovacion-super-secreta-1"
NEW_ACCESS = "acceso-super-secreto-2"


# ── Servidor MCP y de autorización simulado ─────────────────────────────────
class Server:
    def __init__(self, tool_payload: Any = None, expires_in: int = 3600) -> None:
        self.valid = {ACCESS, NEW_ACCESS}
        self.expires_in = expires_in
        self.tool_payload = tool_payload or {"status": "success", "data": {"country": "CO"}}
        self.requests: list[str] = []
        self.token_grants: list[str] = []
        self.tool_calls: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        self.requests.append(f"{request.method} {path}")
        if "oauth-protected-resource" in path:
            return httpx2.Response(
                200, json={"resource": f"{BASE}/mcp", "authorization_servers": [f"{BASE}/auth"]}
            )
        if "oauth-authorization-server" in path or "openid-configuration" in path:
            return httpx2.Response(
                200,
                json={
                    "issuer": f"{BASE}/auth",
                    "authorization_endpoint": f"{BASE}/auth/authorize",
                    "token_endpoint": f"{BASE}/auth/token",
                    "registration_endpoint": f"{BASE}/auth/register",
                    "response_types_supported": ["code"],
                    "code_challenge_methods_supported": ["S256"],
                },
            )
        if path == "/auth/register":
            body = json.loads(request.content)
            return httpx2.Response(201, json=body | {"client_id": "cliente-de-prueba"})
        if path == "/auth/token":
            grant = parse_qs(request.content.decode())["grant_type"][0]
            self.token_grants.append(grant)
            return httpx2.Response(
                200,
                json={
                    "access_token": ACCESS if grant == "authorization_code" else NEW_ACCESS,
                    "refresh_token": REFRESH,
                    "token_type": "Bearer",
                    # Solo el primer token puede nacer vencido: el renovado sirve.
                    "expires_in": self.expires_in if grant == "authorization_code" else 3600,
                },
            )
        return self._mcp(request)

    def _mcp(self, request: httpx2.Request) -> httpx2.Response:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if token not in self.valid:
            return httpx2.Response(401, headers={"www-authenticate": "Bearer"})
        if request.method != "POST":
            return httpx2.Response(405 if request.method == "GET" else 200)
        message = json.loads(request.content)
        if "id" not in message:
            return httpx2.Response(202)
        if message["method"] == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "simulado", "version": "1"},
            }
        else:
            self.tool_calls.append(message["params"]["name"])
            result = {"content": [{"type": "text", "text": json.dumps(self.tool_payload)}]}
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})


def session(server: Server, tmp_path: Path) -> RappiSession:
    return RappiSession(
        storage=FileTokenStorage(tmp_path / "tokens" / "rappi.json"),
        transport=httpx2.MockTransport(server),
    )


async def login(target: RappiSession) -> None:
    url = await target.start_login()
    assert url is not None
    state = parse_qs(urlsplit(url).query)["state"][0]
    await target.finish_login("codigo", state)


# ── Sin sesión o con sesión rechazada ───────────────────────────────────────
async def test_sin_token_pide_login_sin_tocar_la_red(tmp_path: Path) -> None:
    server = Server()
    with pytest.raises(RappiAuthRequired):
        await session(server, tmp_path).call_tool("whoami", {})
    assert server.requests == []


async def test_un_401_pide_login(tmp_path: Path) -> None:
    server = Server()
    target = session(server, tmp_path)
    await login(target)
    server.valid.clear()
    server.requests.clear()
    with pytest.raises(RappiAuthRequired):
        await target.call_tool("whoami", {})
    # Fuera del login no se registra un cliente ni se pide autorización.
    assert not any("register" in r or "authorize" in r for r in server.requests)


async def test_tool_no_permitida(tmp_path: Path) -> None:
    server = Server()
    with pytest.raises(RappiUnavailable):
        await session(server, tmp_path).call_tool("add_coupon", {})
    assert server.requests == []


# ── Login completo y llamada ────────────────────────────────────────────────
async def test_login_y_llamada(tmp_path: Path) -> None:
    server = Server()
    target = session(server, tmp_path)
    assert not target.is_authenticated()
    url = await target.start_login()
    assert url is not None and url.startswith(f"{BASE}/auth/authorize?")
    query = parse_qs(urlsplit(url).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == ["http://localhost:8000/auth/callback"]
    await target.finish_login("codigo", query["state"][0])
    assert target.is_authenticated()
    assert (await target.call_tool("whoami", {}))["status"] == "success"
    # Con sesión vigente no hace falta volver a autorizar.
    assert await target.start_login() is None


async def test_state_distinto_se_rechaza_y_el_login_sigue_pendiente(tmp_path: Path) -> None:
    target = session(Server(), tmp_path)
    url = await target.start_login()
    assert url is not None
    with pytest.raises(RappiAuthRequired):
        await target.finish_login("codigo", "otro-state")
    assert not target.is_authenticated()
    await target.finish_login("codigo", parse_qs(urlsplit(url).query)["state"][0])
    assert target.is_authenticated()


async def test_callback_sin_login_pendiente(tmp_path: Path) -> None:
    with pytest.raises(RappiAuthRequired):
        await session(Server(), tmp_path).finish_login("codigo", "x")


async def test_login_abandonado_se_puede_reiniciar(tmp_path: Path) -> None:
    target = session(Server(), tmp_path)
    first = await target.start_login()
    second = await target.start_login()
    assert first and second and first != second
    await target.aclose()


async def test_renueva_el_token_tras_reiniciar(tmp_path: Path) -> None:
    server = Server()
    await login(session(server, tmp_path))
    # Se envejece el token guardado, como si hubiera pasado el tiempo.
    FileTokenStorage(tmp_path / "tokens" / "rappi.json").write(expires_at=1.0)
    server.requests.clear()
    # Otra instancia: simula el reinicio del contenedor.
    await session(server, tmp_path).call_tool("whoami", {})
    assert server.token_grants[-1] == "refresh_token"
    assert "POST /auth/token" in server.requests


async def test_respuesta_que_no_es_json(tmp_path: Path) -> None:
    server = Server()
    target = session(server, tmp_path)
    await login(target)
    server.tool_payload = "texto suelto"
    with pytest.raises(RappiUnavailable):
        await target.call_tool("view_cart", {})


async def test_servidor_caido(tmp_path: Path) -> None:
    server = Server()
    await login(session(server, tmp_path))

    def broken(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500)

    target = RappiSession(
        storage=FileTokenStorage(tmp_path / "tokens" / "rappi.json"),
        transport=httpx2.MockTransport(broken),
    )
    with pytest.raises(RappiUnavailable):
        await target.call_tool("whoami", {})


# ── Tokens ──────────────────────────────────────────────────────────────────
async def test_los_tokens_no_aparecen_en_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    server = Server(expires_in=-10)
    target = session(server, tmp_path)
    await login(target)
    await target.call_tool("whoami", {})
    server.valid.clear()
    with pytest.raises(RappiAuthRequired):
        await target.call_tool("whoami", {})
    assert server.token_grants[:2] == ["authorization_code", "refresh_token"]
    for secret in (ACCESS, NEW_ACCESS, REFRESH):
        assert secret not in caplog.text
    stored = (tmp_path / "tokens" / "rappi.json").read_text(encoding="utf-8")
    assert REFRESH in stored


def test_archivo_corrupto_equivale_a_sin_sesion(tmp_path: Path) -> None:
    path = tmp_path / "rappi.json"
    path.write_text("{roto", encoding="utf-8")
    assert not FileTokenStorage(path).has_tokens()


def test_ruta_por_defecto() -> None:
    assert FileTokenStorage().path == Path("tokens/rappi.json")
