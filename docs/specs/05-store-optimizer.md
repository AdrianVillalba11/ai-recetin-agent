# 05. Optimizador de tienda

Carpeta: `app/optimizer/`. Funciones puras: recibe `Match` por tienda y devuelve `StorePlan` ordenados.

## Orden de preferencia
1. Más ingredientes obligatorios cubiertos.
2. Entrega inmediata.
3. Menos sustitutos.
4. Menor subtotal estimado.
5. Menor `store_id` (desempate estable).

## Reglas
- Cada carrito es de una sola tienda (R10). La compra puede repartirse en dos (ver abajo); lo que no se consiga se lista como faltante.
- Se entregan hasta 3 planes para que el usuario cambie de tienda.
- Cargos de envío y servicio solo se conocen con el carrito: el subtotal se rotula "estimado".

## Aceptación
- A7, con pruebas por tabla para cada criterio de desempate.
- Mismo resultado sin importar el orden de la entrada.
- Sin tiendas con cobertura mayor que cero: lista vacía, sin error.

## Compra repartida entre tiendas

Se evalúa cada tienda sola y cada par de tiendas de distinto tipo (Rappi lleva un carrito por tipo). Orden: más ingredientes obligatorios, dentro del presupuesto, más ingredientes, menos tiendas, entrega inmediata, menos sustitutos y menor precio.

Con presupuesto se reservan $5.000 por tienda para envío y servicio. Si se pasa, se elige lo más barato; si aún se pasa, se quitan opcionales. Si ni así alcanza, se avisa. Cada tienda se aprueba y se paga por separado.
