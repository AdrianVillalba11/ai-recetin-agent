# /// script
# requires-python = ">=3.12"
# dependencies = ["mcp==2.3.0"]
# ///
"""Comprueba que una aplicación propia puede iniciar sesión en el MCP de Rappi.

Registra el cliente OAuth, abre el navegador y llama solo a `whoami`.
Los tokens quedan en `tokens/rappi.json`, que git ignora.

Uso: uv run scripts/rappi_login_check.py
"""

import asyncio
import json
import sys
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
from mcp import ClientSession
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

# ── Configuración ───────────────────────────────────────────────────────────
# El retorno del login llega a este equipo; el puerto 8000 debe estar libre.
SERVER_URL = "https://mcp.rappi.com/mcp"
PORT = 8000
REDIRECT_URI = f"http://localhost:{PORT}/auth/callback"
TOKEN_FILE = Path(__file__).resolve().parent.parent / "tokens" / "rappi.json"
LOGIN_TIMEOUT_SECONDS = 600


# ── Sesión en disco ─────────────────────────────────────────────────────────
# El SDK pide dónde guardar el cliente registrado y los tokens. Así el
# registro se hace una sola vez y las siguientes ejecuciones no piden login.
class FileTokenStorage:
    def _read(self) -> dict:
        if not TOKEN_FILE.exists():
            return {}
        return json.loads(TOKEN_FILE.read_text(encoding="utf-8"))

    def _write(self, key: str, value: dict) -> None:
        TOKEN_FILE.parent.mkdir(exist_ok=True)
        data = self._read() | {key: value}
        TOKEN_FILE.write_text(json.dumps(data), encoding="utf-8")

    async def get_tokens(self) -> OAuthToken | None:
        data = self._read().get("tokens")
        return OAuthToken.model_validate(data) if data else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._write("tokens", tokens.model_dump(mode="json"))

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        data = self._read().get("client")
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._write("client", client_info.model_dump(mode="json"))


# ── Retorno del login ───────────────────────────────────────────────────────
# Servidor mínimo y temporal: espera el código que Rappi envía al aprobar.
# La validación de `state` y PKCE la hace el SDK.
class CallbackServer:
    """Recibe en local la redirección del login."""

    def __init__(self) -> None:
        self._result: asyncio.Future[AuthorizationCodeResult] | None = None
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._result = asyncio.get_running_loop().create_future()
        self._server = await asyncio.start_server(self._handle, "localhost", PORT)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request_line = (await reader.readline()).decode("latin-1").split()
        target = urlsplit(request_line[1] if len(request_line) > 1 else "/")
        query = {k: v[0] for k, v in parse_qs(target.query).items()}
        found = target.path == "/auth/callback" and "code" in query
        body = "Listo. Puedes cerrar esta pestaña." if found else "Sin código de autorización."
        payload = body.encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n"
            + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
            + payload
        )
        await writer.drain()
        writer.close()
        if found and self._result and not self._result.done():
            self._result.set_result(
                AuthorizationCodeResult(
                    code=query["code"], state=query.get("state"), iss=query.get("iss")
                )
            )

    async def wait(self) -> AuthorizationCodeResult:
        assert self._result is not None
        return await asyncio.wait_for(self._result, LOGIN_TIMEOUT_SECONDS)

    def close(self) -> None:
        if self._server:
            self._server.close()


async def open_browser(url: str) -> None:
    print("Abriendo el navegador. Si no abre, visita:\n" + url, flush=True)
    webbrowser.open(url)


# ── Flujo de la prueba ──────────────────────────────────────────────────────
async def main() -> int:
    # 1. Preparar el login: quiénes somos y a dónde debe volver Rappi.
    callback = CallbackServer()
    await callback.start()
    auth = OAuthClientProvider(
        server_url=SERVER_URL,
        client_metadata=OAuthClientMetadata(
            client_name="ai-recetin-agent",
            redirect_uris=[REDIRECT_URI],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
            scope="basic all",
        ),
        storage=FileTokenStorage(),
        redirect_handler=open_browser,
        callback_handler=callback.wait,
    )
    # 2. Conectar al MCP. El login se dispara solo si no hay un token válido.
    #    Solo se consulta: nada de carrito ni pedidos.
    try:
        async with httpx2.AsyncClient(auth=auth, timeout=30, follow_redirects=True) as http:
            async with streamable_http_client(SERVER_URL, http_client=http) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    result = await session.call_tool("whoami", {})
    finally:
        callback.close()

    # 3. Informar sin imprimir tokens ni datos de la cuenta.
    data = json.loads(result.content[0].text)
    print(f"Tools disponibles: {len(tools.tools)}")
    print(f"whoami: {data.get('status')} | país: {data.get('data', {}).get('country')}")
    tokens = await FileTokenStorage().get_tokens()
    if tokens:
        print(
            f"Token con renovación: {bool(tokens.refresh_token)} | expira en: {tokens.expires_in} s"
        )
    return 0 if data.get("status") == "success" else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
