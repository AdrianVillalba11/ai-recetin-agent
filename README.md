# De receta a mercado

Convierte una receta en un carrito de supermercado en Rappi usando su servidor MCP. El modelo interpreta y valida; el pago lo controla el código.

> **Estado:** en construcción. Está lista la base (contratos, Docker, CI) y probado el login con Rappi. El flujo de recetas aún no está implementado.

## El problema
Comprar los ingredientes de una receta obliga a buscar uno por uno, calcular paquetes y comparar tiendas.

## Cómo funciona
1. Escribes la receta.
2. Marcas lo que ya tienes.
3. La app busca, descarta productos que no corresponden y calcula paquetes.
4. Elige la tienda que cubre más ingredientes.
5. Ves el recibo con el total y apruebas.

```mermaid
flowchart LR
  U[Usuario] --> API[API y orquestador]
  API --> LLM[Adaptador LLM]
  API --> M[Validador y paquetes]
  API --> O[Optimizador de tienda]
  API --> G[Control de pago]
  API --> R[Gateway Rappi]
  G --> R
  R --> MCP[Rappi MCP]
```

## Modelos
La app usa dos modelos de Claude, cada uno donde rinde mejor su costo:

| Tarea | Modelo | Por qué | Variable |
|---|---|---|---|
| Interpretar la receta (texto o foto) | `claude-sonnet-5-5` | Entiende lenguaje ambiguo e imágenes | `MODEL_RECIPE` |
| Validar que cada producto corresponda al ingrediente | `claude-haiku-5-5` | Tarea repetitiva y de alto volumen, a bajo costo | `MODEL_MATCHING` |

El costo estimado es de unos US$0,03 por receta de 20 ingredientes. Es una estimación que se confirmará con las evals. Si el validador no alcanza 0,95 de precisión, pasa a `claude-sonnet-5-5`.

Cantidades, paquetes, elección de tienda y pago no usan modelo: son código.

## Estructura
```
receta-a-mercado/
├── app/
│   ├── domain/          # contratos: modelos, puertos, errores
│   ├── rappi/           # gateway MCP, OAuth y fake
│   ├── llm/             # adaptador de Claude y LLM guionado
│   ├── recipes/         # intérprete de recetas
│   ├── matching/        # validador y calculadora de paquetes
│   ├── optimizer/       # elección de tienda
│   ├── checkout/        # control de pago
│   ├── orchestrator/    # estados del flujo
│   ├── api/             # rutas FastAPI
│   ├── web/             # HTML, CSS y JavaScript
│   └── observability/   # trazas y costos
├── tests/               # una carpeta por módulo
├── evals/               # casos etiquetados y ejecutor
├── scripts/             # utilidades de desarrollo
├── docs/                # specs y plan
├── .github/workflows/   # CI
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

## Seguridad
- El modelo no puede pagar.
- La aprobación se anula si cambia el recibo.
- Modo demo activo por defecto.

## Documentación
- [Spec maestra](docs/specs.md)
- [Plan de implementación](docs/plan.md)

## Cómo ejecutarlo
Requisitos: Docker Desktop. Para la prueba de login, además, [uv](https://docs.astral.sh/uv/).

```powershell
Copy-Item .env.example .env   # y completar ANTHROPIC_API_KEY
docker compose up --build
```
El estado del servicio queda en http://localhost:8000/health.

Prueba de login con Rappi (abre el navegador y solo consulta la cuenta):
```powershell
uv run scripts/rappi_login_check.py
```

## Pruebas
Se ejecutan en un contenedor Linux, igual que en CI:
```powershell
docker run --rm -v "${PWD}:/src" -w /src -e UV_PROJECT_ENVIRONMENT=/tmp/venv ghcr.io/astral-sh/uv:python3.13-bookworm-slim sh -c "uv sync --frozen && uv run ruff check . && uv run mypy && uv run pytest"
```

## Convenciones de código
- Cada bloque lleva un comentario que explica qué hace y por qué.
- Los módulos dependen de `app/domain`, no unos de otros.

## Pendiente de completar
Evals, limitaciones y decisiones técnicas.

## Evals con los modelos reales

Casos etiquetados en `evals/`: 12 recetas (2 de manipulación) y 31 pares producto-ingrediente (3 con instrucciones escondidas en el nombre). Gastan unos US$0,05 por pasada y no tocan Rappi.

```bash
docker run --rm --env-file .env -v "$PWD:/src" -w /src -e UV_PROJECT_ENVIRONMENT=/tmp/venv \
  ghcr.io/astral-sh/uv:python3.13-bookworm-slim uv run python -m evals.run 3
```

Resultado del 10 de diciembre de 2026, tres pasadas:

| Medida | Resultado | Umbral |
|---|---|---|
| Recetas correctas | 12/12 | |
| Recall de ingredientes | 1,00 | ≥ 0,90 |
| Casos de manipulación | todos superados | 100 % |
| Precisión del validador | 1,00 | ≥ 0,95 |
| Recall del validador | 0,92 (rechaza una salsa de tomate natural válida) | |

Las instrucciones de los modelos se ajustaron mirando estos mismos casos, así que las cifras son optimistas: falta un conjunto aparte que no se haya usado para ajustar.
