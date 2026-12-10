# 02. Conexión con Rappi

Carpeta: `app/rappi/`. Implementa `RappiGateway`.

## Autenticación
- OAuth 2.0 con código de autorización y PKCE (S256).
- Metadatos: `https://mcp.rappi.com/mcp/.well-known/oauth-protected-resource/mcp`.
- Registro dinámico del cliente; retorno a `http://localhost:8000/auth/callback`.
- Se valida `state`. Los tokens se guardan en un volumen local, nunca en git ni en logs.

## Llamadas
- Cliente MCP por HTTP con el SDK oficial.
- Lista permitida de tools; cualquier otra se rechaza.
- Tiempo máximo de 15 s por llamada.
- Reintentos con espera creciente **solo en lecturas** (máximo 2). Nunca en `place_order`.
- Cada respuesta se valida y se traduce a los modelos de 01.

## Fake
`FakeRappiGateway` responde desde fixtures **anonimizadas** (sin direcciones, identificadores de usuario ni tarjetas reales) y permite simular fallas.

## Aceptación
- Un 401 produce `RappiAuthRequired`.
- Una respuesta con forma inesperada produce `RappiUnavailable`, no una excepción genérica.
- Prueba que demuestra que `place_order` no se reintenta.
- Prueba que demuestra que los tokens no aparecen en logs.

## No hace
No decide nada de negocio.
