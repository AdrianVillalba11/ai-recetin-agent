# 05. Optimizador de tienda

Carpeta: `app/optimizer/`. Funciones puras: recibe `Match` por tienda y devuelve `StorePlan` ordenados.

## Orden de preferencia
1. Más ingredientes obligatorios cubiertos.
2. Entrega inmediata.
3. Menos sustitutos.
4. Menor subtotal estimado.
5. Menor `store_id` (desempate estable).

## Reglas
- Una sola tienda (R10). Los faltantes se listan, no se reparten.
- Se entregan hasta 3 planes para que el usuario cambie de tienda.
- Cargos de envío y servicio solo se conocen con el carrito: el subtotal se rotula "estimado".

## Aceptación
- A7, con pruebas por tabla para cada criterio de desempate.
- Mismo resultado sin importar el orden de la entrada.
- Sin tiendas con cobertura mayor que cero: lista vacía, sin error.
