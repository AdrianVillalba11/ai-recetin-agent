# 08. Calidad y operación

## Evals

| Capa | Qué | Umbral |
|---|---|---|
| Unitarias e integración | pytest sin red ni tokens | 100 % pasa; cobertura de `matching`, `optimizer`, `checkout` ≥ 90 % |
| Tipos y estilo | mypy y ruff | Sin errores |
| Mutation testing | mutmut sobre `checkout` y `matching` (dentro de Docker) | Ninguna defensa sin prueba |
| Pantalla | Playwright en `tests/ui`, con Rappi y modelos simulados | El flujo completo pasa |
| Modelo real: recetas | 12 casos en `evals/recipes.jsonl`, incluidos 2 adversariales | Recall de ingredientes ≥ 0,9; adversariales 100 % |
| Modelo real: validador | 31 pares etiquetados en `evals/matching.jsonl` | Precisión ≥ 0,95 al aceptar productos |

Cada pasada imprime sus llamadas y su costo. Las cifras medidas el 2026-12-10 están en el README.

**Mutation testing (2026-12-10):** 545 de 560 alteraciones detectadas (97 %). Las 15 restantes son equivalentes: cambian el texto del código, no lo que hace (por ejemplo, `ascii` por `ASCII`). Se corre a mano, no en CI.

## Guardrails
R1 a R13 de la spec maestra. Además: límites de tamaño de entrada, lista permitida de tools, topes de búsquedas y reintentos, secretos solo en `.env`.

## Alucinaciones
El modelo solo elige entre ids recibidos; precios y totales vienen de Rappi; salida con esquema; "no sé" permitido como faltante.

## Costo y latencia
Interpretar la receta (texto o foto): `claude-sonnet-5-5`. Validar productos: `claude-haiku-5-5`; si no llega al umbral de la eval, pasa a Sonnet. Los modelos se configuran por variable de entorno. Validación en lote, búsquedas en paralelo, caché de búsquedas por 10 minutos y de instrucciones si el proveedor lo permite. El parseo y los cálculos no usan modelo.

## Observabilidad
`out/log.jsonl`: sesión, etapa, tool o modelo, duración, tokens, costo estimado y resultado. Sin direcciones, tarjetas ni tokens. Endpoint `/health`.

## Docker
Imagen en varias etapas, usuario sin privilegios, `docker compose up` levanta todo. Volumen para tokens y logs. Puerto publicado solo en `127.0.0.1`.

## CI
GitHub Actions en cada push: ruff, mypy, pytest, prueba de la pantalla y construcción de la imagen. Sin secretos y sin despliegue.

## Seguridad y manipulación

| Riesgo | Defensa |
|---|---|
| Instrucciones escondidas en la receta | El modelo no tiene herramientas, la salida tiene esquema fijo y el texto va entre etiquetas que el usuario no puede cerrar |
| Instrucciones escondidas en nombres de productos | El validador solo acepta o rechaza claves conocidas; precios e ids salen de Rappi |
| Artículos que no son comida | Se prohíben en las instrucciones y se prueban en los evals; el usuario aprueba el recibo |
| Cantidades o textos desmedidos | Topes en código: cantidad por ingrediente, 30 paquetes por producto y largo de textos |
| Gasto de API | Máximo 10 recetas por sesión, 50 búsquedas por receta y 20 por minuto |
| Otro sitio web llamando a la app local | Solo `localhost`, cabecera propia en los cambios, política de contenido estricta |
| Fuga por logs | Sin log de acceso (llevaría el código OAuth) y trazas con campos permitidos |
| Peticiones enormes | Máximo 8 MB, revisado antes de leer el cuerpo |
| Contenedor | Usuario sin privilegios, sin capacidades y puerto solo en `127.0.0.1` |

Límites conocidos: una foto con instrucciones escondidas no se ha probado, y el servicio no tiene usuarios ni autenticación propia: está pensado para correr en el equipo de una persona.
