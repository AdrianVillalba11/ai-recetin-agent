# 07. Orquestador, API e interfaz

Carpetas: `app/orchestrator/`, `app/api/`, `app/web/`. Se implementa cuando 02 a 06 estén listos.

## Estados
`NEW → RECIPE_READY → SEARCHED → CART_READY → APPROVED → ORDERED | DEMO_COMPLETE`

Editar la lista o cambiar de tienda devuelve la sesión a `RECIPE_READY` o `SEARCHED` y anula la aprobación.

## API

| Método | Ruta | Hace |
|---|---|---|
| GET | `/auth/login`, `/auth/callback` | Login con Rappi |
| POST | `/api/recipe` | Interpreta texto o foto |
| PUT | `/api/recipe/ingredients` | Editar y marcar "ya lo tengo" |
| POST | `/api/search` | Busca, valida y ordena tiendas |
| POST | `/api/cart` | Crea el carrito de la tienda elegida y devuelve el recibo |
| POST | `/api/approve` | Aprueba el recibo |
| POST | `/api/pay` | Paga o simula |
| GET | `/health` | Estado del servicio |

Una transición no permitida responde 409.

## Interfaz
HTML, CSS y JavaScript servidos por FastAPI, sin Node. Si sobra tiempo, se migra a React sin cambiar la API.

Estilo visual inspirado en la app de Rappi (color naranja, tarjetas de producto, carrito lateral, diseño para celular), tomando como referencia su web pública. No usa su logotipo y se identifica como prototipo, no como producto oficial.

Una sola página: receta, lista editable, productos por tienda, recibo y botón. Muestra sustitutos, faltantes, avisos y una banda visible de "MODO DEMO". El progreso de la búsqueda se ve en pantalla.

Antes de crear el carrito, avisa que reemplaza el que haya en esa tienda.

## Topes
Máximo 40 búsquedas por receta, 5 en paralelo, y 10 recetas por sesión.

## Aceptación
- A3 y A12.
- Prueba de punta a punta con `FakeRappiGateway` y `ScriptedLLM`.
- El servidor escucha solo en la máquina local. V1 es de un solo usuario.

## Presupuesto y tiempo máximo

Si ninguna opción alcanza, la pantalla dice cuánto costaría la más barata. Si los recibos se pasan del presupuesto, el servidor exige una confirmación explícita para aprobar. Una búsqueda completa se detiene a los 180 segundos.

## Empezar de nuevo

`POST /api/reset` borra la receta, las opciones, el recibo y la aprobación. No reinicia los topes de la sesión ni vacía el carrito de Rappi. La foto elegida se puede quitar antes de leer la receta.
