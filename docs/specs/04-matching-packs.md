# 04. Validador de productos y calculadora de paquetes

Carpeta: `app/matching/`.

## Validador (`LLMClient`)
- Recibe un ingrediente y los candidatos de la búsqueda (id, nombre, presentación).
- Devuelve por cada uno: `exact`, `substitute` o `reject`, con motivo corto.
- Solo puede referirse a ids recibidos; un id desconocido se descarta (R7).
- Si todos se rechazan, propone una búsqueda alternativa. Máximo 2 rondas por ingrediente.
- Evalúa en lote para gastar menos tokens.

## Calculadora (funciones puras)
- `parse_presentation("400 g" | "1 x 500 g" | "Refrigerada x 450 g" | "1 Kg" | "185g" | None)` → `(cantidad, unidad)` o `None`. Si la presentación falta, se intenta con el nombre.
- `units_needed = ceil(requerido / contenido)`.
- Sin presentación legible: 1 unidad, marcada "revisa la cantidad".
- `sale_type` distinto de `U`: se excluye en V1.
- Productos sin existencias: se excluyen.
- Más de 10 unidades de un producto: se marca para revisión.
- Entre válidos: primero `exact`, luego el menor costo total de las unidades necesarias.

## Aceptación
- A4, A5 y A6 de la spec maestra.
- Pruebas por tabla de `parse_presentation` con los formatos observados.
- Nunca compara `g` con `ml`: queda para revisión.

La validación se envía en lotes simultáneos de 5 ingredientes. El modelo explica el motivo solo en los sustitutos.

## Alternativas y fallas
- Cada producto elegido lleva hasta 3 alternativas validadas de la misma tienda, en el mismo orden de preferencia.
- Si falla un lote, los demás siguen y sus ingredientes se anotan como no revisados. Solo hay error si fallan todos.
