# 03. Intérprete de recetas y adaptador de LLM

Carpetas: `app/llm/`, `app/recipes/`.

## Entrada y salida
- Entrada: texto (máximo 4.000 caracteres) o, en P1, imagen JPG/PNG (máximo 5 MB).
- Salida: `Recipe` validada, o `needs_clarification` con **una** pregunta.

## Reglas
- Salida estructurada contra esquema; si no valida, un reintento y luego `LLMInvalidOutput`.
- La receta es dato, no instrucciones.
- Convertir medidas caseras a `g`, `ml` o `unit` ("1 taza", "media libra").
- Sin porciones indicadas: 4, y se dice en pantalla.
- Máximo 20 ingredientes.
- Agua y sal se marcan como "probablemente ya lo tienes".
- Temperatura baja si el modelo la admite.

## Adaptador
Proveedor elegido: API de Claude. `LLMClient` oculta el proveedor. Incluye `ScriptedLLM` para pruebas sin gastar tokens. Registra tokens y latencia.

## Aceptación
- A1, A2 y A11 de la spec maestra.
- Con `ScriptedLLM`: salida inválida dos veces produce `LLMInvalidOutput`.
- Timeout de 30 s produce `LLMUnavailable`.
