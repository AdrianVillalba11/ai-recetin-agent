# Plan de implementación

## Orden

| Ola | Trabajo | En paralelo | Termina cuando |
|---|---|---|---|
| 0a | **Prueba de login OAuth desde código propio** | no | Una llamada a `whoami` responde |
| 0b | Esqueleto del proyecto y contratos (01) | no | Tipos y pruebas base en verde |
| 1 | 02 Rappi, 03 Recetas, 04 Matching, 05 Optimizador, 06 Pago | **sí, un frente por spec** | Cada módulo pasa sus pruebas |
| 2 | 07 Orquestador, API e interfaz | no | Flujo completo con fakes y luego real en demo |
| 3 | Docker, CI, evals, README, presentación | parcial | `docker compose up` desde cero funciona |

Si 0a falla, se replantea la conexión antes de construir nada más.

## Reglas para el trabajo en paralelo
- Cada frente toca solo su carpeta y sus pruebas (`tests/<módulo>/`).
- Los contratos y las dependencias no se modifican sin revisarlo primero.
- Pruebas primero, a partir de los criterios de aceptación.
- Las pruebas no llaman a Rappi real.
- Cada resultado se revisa antes de integrarlo.

## Si falta tiempo
Se recorta en este orden: P2, foto, cupón, presupuesto, mutation testing. Al final solo quedaron fuera P2 y el cupón. No se recortan control de pago, pruebas ni README.
