"""Sesión real con el MCP de Rappi: OAuth, tokens en disco y llamada a tools.

Uso desde la capa web:

    session = RappiSession()
    gateway = McpRappiGateway(session.call_tool)
    # GET /auth/login
    url = await session.start_login()          # None si ya hay sesión
    # GET /auth/callback?code=...&state=...&iss=...
    await session.finish_login(code, state, iss)

Aquí no se abre navegador ni se escucha en ningún puerto: la redirección y la
ruta de retorno son del servidor web. Fuera del login, nunca se inicia una
autorización: se lanza `RappiAuthRequired`.
"""

import asyncio
import json
import os
import secrets
import time
from collections.abc import Awaitable, Callable, Generator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
from mcp import ClientSession
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
    ProtectedResourceMetadata,
)
from mcp_types import CallToolRequest, CallToolRequestParams, CallToolResult, TextContent
from pydantic import AnyUrl

from app.domain.errors import RappiAuthRequired, RappiRateLimited, RappiUnavailable
from app.rappi.gateway import ALLOWED_TOOLS, TIMEOUT_SECONDS

SERVER_URL = "https://mcp.rappi.com/mcp"
REDIRECT_URI = "http://localhost:8000/auth/callback"
# Relativa a la carpeta de trabajo: en Docker es el volumen /srv/tokens.
TOKEN_PATH = Path("tokens/rappi.json")
LOGIN_TIMEOUT_SECONDS = 600.0
# Con menos vida que esto, el token se renueva por el camino de OAuth.
EXPIRY_MARGIN_SECONDS = 120.0


# ── Sesión en disco ─────────────────────────────────────────────────────────
# Guarda el cliente registrado, los tokens, cuándo vencen y los metadatos del
# servidor de autorización. Los dos últimos permiten renovar tras un reinicio:
# el SDK no los conserva por su cuenta. Nada de esto se escribe en logs.
class FileTokenStorage:
    def __init__(self, path: Path = TOKEN_PATH) -> None:
        self.path = path

    def read(self) -> dict[str, Any]:
        # Un archivo ausente o dañado equivale a no tener sesión.
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def write(self, **values: Any) -> None:
        # Se escribe aparte y se reemplaza: un corte no deja el archivo a medias.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(self.read() | values, file)
        os.replace(temporary, self.path)

    def has_tokens(self) -> bool:
        return bool(self.read().get("tokens"))

    async def get_tokens(self) -> OAuthToken | None:
        data = self.read().get("tokens")
        return OAuthToken.model_validate(data) if data else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        expires_at = None if tokens.expires_in is None else time.time() + tokens.expires_in
        self.write(tokens=tokens.model_dump(mode="json"), expires_at=expires_at)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        data = self.read().get("client")
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.write(client=client_info.model_dump(mode="json"))


# ── Proveedor OAuth que sobrevive a reinicios ───────────────────────────────
# Usa dos métodos internos del SDK; por eso `mcp` está fijado en 2.3.0 y la
# prueba de renovación avisa si cambian.
class _PersistentOAuthProvider(OAuthClientProvider):
    def __init__(self, storage: FileTokenStorage, **options: Any) -> None:
        super().__init__(storage=storage, **options)
        self._file = storage

    async def _initialize(self) -> None:
        await super()._initialize()
        saved = self._file.read()
        if saved.get("expires_at") is not None:
            self.context.token_expiry_time = float(saved["expires_at"])
        if saved.get("oauth_metadata"):
            self.context.oauth_metadata = OAuthMetadata.model_validate(saved["oauth_metadata"])
        if saved.get("resource_metadata"):
            self.context.protected_resource_metadata = ProtectedResourceMetadata.model_validate(
                saved["resource_metadata"]
            )

    async def _handle_token_response(self, response: httpx2.Response) -> None:
        await super()._handle_token_response(response)
        oauth = self.context.oauth_metadata
        resource = self.context.protected_resource_metadata
        self._file.write(
            oauth_metadata=oauth.model_dump(mode="json") if oauth else None,
            resource_metadata=resource.model_dump(mode="json") if resource else None,
        )


# ── Token vigente: sin candado ──────────────────────────────────────────────
# El proveedor OAuth del SDK retiene un candado durante toda la petición, así que
# las búsquedas simultáneas harían fila. Mientras el token sirva basta con
# enviarlo; renovar sigue pasando por el proveedor, de a una vez.
class _Bearer(httpx2.Auth):
    def __init__(self, token: str) -> None:
        self._token = token

    def auth_flow(
        self, request: httpx2.Request
    ) -> Generator[httpx2.Request, httpx2.Response, None]:
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request


# ── Utilidades ──────────────────────────────────────────────────────────────
def _needs_login(error: BaseException) -> bool:
    # El SDK usa grupos de tareas: el error puede llegar envuelto.
    if isinstance(error, BaseExceptionGroup):
        return any(_needs_login(inner) for inner in error.exceptions)
    return isinstance(error, RappiAuthRequired)


def _seconds(value: str | None) -> float:
    # Sin un número válido se asume medio minuto.
    return float(value) if value and value.isdigit() else 30.0


def _payload(result: CallToolResult) -> dict[str, Any]:
    # Rappi responde JSON en el primer bloque de texto.
    data: Any = None
    # Si el primer bloque no sirve, se prueba el contenido estructurado.
    if result.content and isinstance(result.content[0], TextContent):
        try:
            data = json.loads(result.content[0].text)
        except ValueError:
            data = None
    if data is None:
        data = result.structured_content
    if not isinstance(data, dict):
        raise RappiUnavailable("Respuesta inesperada de Rappi: no es un objeto JSON")
    # Un error de tool sin estado propio no debe parecer un éxito.
    if result.is_error and (data.get("status") in (None, "success")):
        data = data | {"status": "error"}
    payload: dict[str, Any] = data
    return payload


async def _no_redirect(url: str) -> None:
    raise RappiAuthRequired("Se necesita iniciar sesión en Rappi")


async def _no_callback() -> AuthorizationCodeResult:
    raise RappiAuthRequired("Se necesita iniciar sesión en Rappi")


class RappiSession:
    """Login desde la web y llamada autenticada a las tools de Rappi."""

    def __init__(
        self,
        storage: FileTokenStorage | None = None,
        *,
        server_url: str = SERVER_URL,
        redirect_uri: str = REDIRECT_URI,
        transport: httpx2.AsyncBaseTransport | None = None,  # solo para pruebas
        login_timeout: float = LOGIN_TIMEOUT_SECONDS,
    ) -> None:
        self._storage = storage or FileTokenStorage()
        self._server_url = server_url
        self._redirect_uri = redirect_uri
        self._transport = transport
        self._login_timeout = login_timeout
        # Un proveedor compartido: su candado evita dos renovaciones a la vez.
        self._provider: _PersistentOAuthProvider | None = None
        self._login_lock = asyncio.Lock()
        self._login: asyncio.Task[dict[str, Any]] | None = None
        self._code: asyncio.Future[AuthorizationCodeResult] | None = None
        self._state: str | None = None

    def is_authenticated(self) -> bool:
        """Hay tokens guardados. Rappi todavía puede rechazarlos al usarlos."""
        return self._storage.has_tokens()

    def _new_provider(
        self,
        redirect: Callable[[str], Awaitable[None]],
        callback: Callable[[], Awaitable[AuthorizationCodeResult]],
    ) -> _PersistentOAuthProvider:
        return _PersistentOAuthProvider(
            self._storage,
            server_url=self._server_url,
            client_metadata=OAuthClientMetadata(
                client_name="receta-a-mercado",
                redirect_uris=[AnyUrl(self._redirect_uri)],
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
                token_endpoint_auth_method="none",
                scope="basic all",
            ),
            redirect_handler=redirect,
            callback_handler=callback,
        )

    # ── Una conexión MCP por llamada ────────────────────────────────────────
    async def _run(
        self,
        auth: httpx2.Auth,
        name: str,
        arguments: dict[str, Any],
        on_response: Callable[[httpx2.Response], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        async with httpx2.AsyncClient(
            auth=auth,
            timeout=TIMEOUT_SECONDS,
            transport=self._transport,
            event_hooks={"response": [on_response] if on_response else []},
        ) as http:
            async with streamable_http_client(self._server_url, http_client=http) as streams:
                async with ClientSession(streams[0], streams[1]) as client:
                    await client.initialize()
                    # Se envía la petición directa: `call_tool` del SDK puede
                    # hacer otra consulta después y perder la respuesta de un pago.
                    result = await client.send_request(
                        CallToolRequest(
                            params=CallToolRequestParams(name=name, arguments=arguments)
                        ),
                        CallToolResult,
                    )
        return _payload(result)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Un solo intento. Los reintentos y el límite total los pone el gateway."""
        if name not in ALLOWED_TOOLS:
            raise RappiUnavailable(f"Tool no permitida: {name}")
        if not self._storage.has_tokens():
            raise RappiAuthRequired("Se necesita iniciar sesión en Rappi")

        # Ante un 401 se corta de inmediato: así el SDK no registra clientes ni
        # inicia autorizaciones, y no repite la petición (importante al pagar).
        rejected = False
        retry_after: float | None = None

        async def stop_on_401(response: httpx2.Response) -> None:
            nonlocal rejected, retry_after
            if response.status_code == 429:
                retry_after = _seconds(response.headers.get("retry-after"))
                raise RappiRateLimited(retry_after)
            if response.status_code == 401:
                rejected = True
                raise RappiAuthRequired("Rappi rechazó la sesión")

        auth: httpx2.Auth | None = self._fresh_token()
        if auth is None:
            if self._provider is None:
                self._provider = self._new_provider(_no_redirect, _no_callback)
            auth = self._provider
        try:
            return await self._run(auth, name, arguments, stop_on_401)
        except RappiUnavailable:
            raise
        except Exception as error:
            if retry_after is not None:
                raise RappiRateLimited(retry_after) from None
            if rejected or _needs_login(error):
                self._provider = None
                raise RappiAuthRequired("Se necesita iniciar sesión en Rappi") from None
            # No se copia el error original: puede incluir datos de la petición.
            raise RappiUnavailable(f"Rappi no respondió ({name})") from None

    def _fresh_token(self) -> _Bearer | None:
        saved = self._storage.read()
        expires_at = saved.get("expires_at")
        token = (saved.get("tokens") or {}).get("access_token")
        if not token or expires_at is None:
            return None
        if float(expires_at) - time.time() < EXPIRY_MARGIN_SECONDS:
            return None
        return _Bearer(token)

    # ── Login desde la web ──────────────────────────────────────────────────
    # El SDK hace todo el flujo dentro de una petición. Por eso corre en una
    # tarea aparte que entrega la URL y luego espera el código del retorno.
    async def start_login(self) -> str | None:
        """Devuelve la URL de autorización, o None si la sesión ya sirve."""
        async with self._login_lock:
            await self.aclose()
            loop = asyncio.get_running_loop()
            url: asyncio.Future[str] = loop.create_future()
            code: asyncio.Future[AuthorizationCodeResult] = loop.create_future()

            async def redirect(authorization_url: str) -> None:
                if not url.done():
                    url.set_result(authorization_url)

            async def callback() -> AuthorizationCodeResult:
                return await asyncio.wait_for(code, self._login_timeout)

            provider = self._new_provider(redirect, callback)
            task = asyncio.create_task(self._run(provider, "whoami", {}))
            # Un login abandonado no debe dejar errores sin recoger.
            task.add_done_callback(lambda done: done.cancelled() or done.exception())
            self._login, self._code = task, code

            waiting: set[asyncio.Future[Any]] = {url, task}
            await asyncio.wait(waiting, timeout=TIMEOUT_SECONDS, return_when="FIRST_COMPLETED")
            if url.done():
                self._state = parse_qs(urlsplit(url.result()).query).get("state", [None])[0]
                return url.result()
            if task.done() and task.exception() is None:
                self._login = None
                self._provider = None
                return None
            await self.aclose()
            raise RappiUnavailable("No se pudo iniciar el login de Rappi")

    async def finish_login(self, code: str, state: str, iss: str | None = None) -> None:
        """Completa el login con lo que llegó a /auth/callback."""
        task, pending, expected = self._login, self._code, self._state
        if task is None or pending is None or expected is None or task.done() or pending.done():
            raise RappiAuthRequired("No hay un login pendiente; vuelve a empezar")
        # Un retorno ajeno no cancela el login en curso. El SDK vuelve a validar.
        if not secrets.compare_digest(state.encode(), expected.encode()):
            raise RappiAuthRequired("El retorno del login no corresponde a esta sesión")
        pending.set_result(AuthorizationCodeResult(code=code, state=state, iss=iss))
        try:
            await asyncio.wait_for(task, TIMEOUT_SECONDS)
        except Exception:
            raise RappiAuthRequired("Rappi no aceptó el login; vuelve a intentarlo") from None
        finally:
            self._login = self._code = self._state = None
            self._provider = None

    async def aclose(self) -> None:
        """Cancela un login a medias."""
        task, self._login, self._code, self._state = self._login, None, None, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait({task})
