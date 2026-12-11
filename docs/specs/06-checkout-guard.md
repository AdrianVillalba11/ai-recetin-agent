# 06. Control de pago

Carpeta: `app/checkout/`. Es el único módulo que puede llamar a `place_order`.

## Flujo
1. `receipt_hash` = hash de tienda, líneas (id, unidades, precio), total, dirección y método de pago.
2. `approve(hash)` crea una aprobación de un solo uso que vence en 5 minutos.
3. `pay(approval)`:
   1. Toma un candado por sesión.
   2. Verifica que la aprobación exista, no esté usada ni vencida.
   3. Vuelve a consultar `view_cart` y compara el hash.
   4. Consulta pedidos activos (R5).
   5. Marca la aprobación como usada **antes** de llamar.
   6. Si `DEMO_MODE`, devuelve un resultado simulado y no llama.
   7. Llama a `place_order` una vez.
4. Si el resultado es desconocido (timeout), no reintenta: consulta pedidos activos e informa.

Además, tras enviar un pedido se bloquea un nuevo pago a la misma tienda durante 15 minutos, aunque Rappi aún no lo liste. Solo se levanta si Rappi dice claramente que no hubo pedido.

## Recibos que no se pueden pagar
Un recibo sin líneas, con total cero o con algo agotado no se aprueba ni se paga. El mensaje nombra los productos agotados y la pantalla ofrece cambiarlos o quitarlos.

## Errores de pago

| Código | Salida para el usuario |
|---|---|
| `user_has_debt` | Monto pendiente y enlace de pago de deuda |
| `payment_method_not_chargeable` | Elegir otro método o enlace manual |
| `payment_method_unconfirmed` | Seleccionar método de nuevo o enlace manual |
| `payment_method_challenge_required` | Enlace manual |

## Aceptación
- A8, A9, A10 y A13.
- Cada verificación tiene una prueba que falla si se elimina (mutation testing, resultados en `08-quality-ops.md`).
