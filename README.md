# De receta a mercado

Convierte una receta en un carrito de supermercado en Rappi usando su servidor MCP. El modelo interpreta y valida; el pago lo controla el código.

> **Estado:** en diseño. Aún no hay código ejecutable.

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

## Pendiente de completar
Requisitos, configuración, ejecución con Docker, pruebas, evals, limitaciones y decisiones técnicas.
