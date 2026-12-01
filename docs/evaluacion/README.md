# Evaluación: agente con herramientas frente al modelo solo y a una línea base

Todo lo de esta carpeta sale de `python -m agente_energia.evaluacion`: locales **sintéticos** con anomalías inyectadas
de verdad conocida que ningún sistema ve. Los archivos `tanda_*.json` y `comprobacion_*.json` son los resultados tal
cual los escribió el arnés. `resultados_final.json` **no**: es un montaje (ver la nota bajo la tabla principal).

## Resultado principal

| Sistema | Corridas | Precisión | Recall | F1 | Hallazgos inventados | Tiempo medio | Tokens de entrada | Informes aprobados | Cifras respaldadas |
|---|---|---|---|---|---|---|---|---|---|
| Línea base estadística (detectores sin modelo) | 6 | 100,0 % | 100,0 % | 100,0 % | 0 | 0,13 s | 0 | n/a | n/a |
| Modelo solo, sin herramientas | 6 | 54,5 % | 75,0 % | 63,2 % | 15 | 560,19 s | 51.958 | n/a | n/a |
| Agente con herramientas | 18 | 100,0 % | 94,4 % | 97,1 % | 0 | 86,31 s | 18.123 | 88,9 % | 100,0 % |

- **De dónde sale cada fila:** la línea base y el agente son de la **tanda 5** (18 corridas, 3 repeticiones por local)
  y el modelo solo es de la **tanda 4** (6 corridas, 1 repetición). Son corridas distintas sobre los mismos 6 locales,
  reunidas en `resultados_final.json`; el modelo solo no se repitió 3 veces porque cada repetición tarda ~9 minutos.
- **Cifras respaldadas:** se mide sobre el informe final, **después de la ronda de corrección** que el flujo permite
  (una como máximo); la tasa del primer borrador no se registró.
- **6 locales** (3 sedes × 2 semillas) de 14 días, con 4 tipos de anomalía inyectada: consumo fuera de horario,
  pico en hora punta, contador congelado y lectura imposible (4 anomalías por local).
- **Modelo:** Qwen3.5-9B servido en local (`transformers serve`), el mismo para el agente, el modelo solo y el
  revisor, con un tope de 8 000 tokens por respuesta.
- **Línea base:** los mismos detectores deterministas que el agente tiene como herramientas, sin modelo de lenguaje.
- **Modelo solo:** recibe la tabla horaria de las mediciones y ninguna herramienta. Como la tabla completa de un local
  (~45 000 tokens) hace que el servidor local falle, se le manda **un punto a la vez**: no puede cruzar un medidor con
  otro. Con un servidor de más contexto esta comparación cambiaría: no extrapolar.
- **Agente:** el flujo del producto (herramientas, verificador de cifras y revisor independiente), 3 repeticiones por local.
  El modelo solo se midió con 1 repetición porque cada una tarda ~9 minutos.

## Cómo leerlo (reservas que importan)

1. **La línea base no es una prueba independiente.** Sus reglas son las que el agente tiene como herramientas y se
   afinaron contra el mismo generador sintético: su 100 % dice que generador y detectores coinciden, no que detecte bien
   en un local real. El agente no puede superar a su propia herramienta: **lo que añade es la explicación en lenguaje de
   negocio y la verificación de cada cifra**, no detectar más.
2. **La ventaja medida es no inventar.** En 36 corridas del agente (tandas 3, 4 y 5) hubo **0
   hallazgos inventados**. El modelo solo inventó 15 en 6 corridas.
3. **El recall del agente depende de que el modelo deje la lista JSON.** Es la forma en que se puntúa. En la tanda 5,
   una de las 18 corridas entregó un informe en prosa y olvidó el bloque final: sus 4 anomalías cuentan como no
   encontradas aunque la herramienta las hubiera detectado (de ahí el 94,4 %: 68 de 72). En otra, un elemento de la
   lista no era válido y se descartó, sin perder ninguna anomalía real. Por eso el recall varió entre tandas (abajo).
4. **Pocos casos.** Con 6 locales las diferencias de pocos puntos no son significativas. Las repeticiones aportan poco:
   en los pares guardados el modelo dio exactamente el mismo texto, así que los casos independientes son los locales.
5. **El tope de tokens importa.** El modelo local escribe su razonamiento dentro de la respuesta y deja la lista al final:
   con 3 000 tokens se cortaron 4 de 12 respuestas del modelo solo, y eso lo castigaba por el tope y no por su razonamiento.

## Tandas 3 a 5, también las que no favorecen

Hubo dos tandas anteriores que **no se publican** porque medían un defecto del arnés y no al sistema: la primera dio
0 aciertos de 48 al modelo solo porque la tabla no traía el año de cada fila (el modelo fechaba en 2024 o 2025 y el
emparejador lo descartaba); la segunda usó un tope de 1 500 tokens que cortó 10 de 48 respuestas del modelo solo y 1 de
12 del agente. Se corrigieron los dos defectos (la tabla lleva el año; el tope es de 8 000) y no se conservaron sus
JSON, así que esas cifras no se pueden reproducir desde el repo.

| Sistema | Corridas | Precisión | Recall | F1 | Hallazgos inventados | Tiempo medio | Tokens de entrada | Informes aprobados | Cifras respaldadas |
|---|---|---|---|---|---|---|---|---|---|
| Tanda 3 · agente (tope de 3 000 tokens) | 12 | 100,0 % | 100,0 % | 100,0 % | 0 | 95,89 s | 16.928 | 83,3 % | 100,0 % |
| Tanda 3 · modelo solo (tope de 3 000 tokens) | 12 | 54,8 % | 70,8 % | 61,8 % | 28 | 447,79 s | 51.958 | n/a | n/a |
| Tanda 4 · agente (tope de 8 000 tokens) | 6 | 100,0 % | 66,7 % | 80,0 % | 0 | 74,02 s | 18.697 | 100,0 % | 100,0 % |
| Tanda 4 · modelo solo (tope de 8 000 tokens) | 6 | 54,5 % | 75,0 % | 63,2 % | 15 | 560,19 s | 51.958 | n/a | n/a |
| Tanda 5 · agente (tope de 8 000 tokens) | 18 | 100,0 % | 94,4 % | 97,1 % | 0 | 86,31 s | 18.123 | 88,9 % | 100,0 % |
| Dos locales del modelo solo repetidos con 8 000 | 2 | 66,7 % | 75,0 % | 70,6 % | 3 | 596,98 s | 51.960 | n/a | n/a |

La tanda 4 dejó al agente en 66,7 % de recall porque en 2 de sus 6 corridas faltó la lista JSON;
la tanda 3 lo dejó en 100,0 %. Las tres tandas comparten locales, detectores y modelo; difieren en el tope de tokens
(la 3 usó 3 000; la 4 y la 5, 8 000) y en las repeticiones (2, 1 y 3 por local): no son réplicas idénticas, y por eso
se publican las tres.

## Detalle por tipo de anomalía (tanda 5, agente)

| Tipo | Aciertos | Falsos positivos | No encontradas | Precisión | Recall |
|---|---|---|---|---|---|
| consumo_nocturno | 17 | 0 | 1 | 100,0 % | 94,4 % |
| pico_hora_punta | 17 | 0 | 1 | 100,0 % | 94,4 % |
| contador_plano | 17 | 0 | 1 | 100,0 % | 94,4 % |
| lectura_imposible | 17 | 0 | 1 | 100,0 % | 94,4 % |

## Detalle por tipo de anomalía (tanda 4, modelo solo)

| Tipo | Aciertos | Falsos positivos | No encontradas | Precisión | Recall |
|---|---|---|---|---|---|
| consumo_nocturno | 6 | 7 | 0 | 46,2 % | 100,0 % |
| pico_hora_punta | 3 | 0 | 3 | 100,0 % | 50,0 % |
| contador_plano | 6 | 5 | 0 | 54,5 % | 100,0 % |
| lectura_imposible | 3 | 3 | 3 | 50,0 % | 50,0 % |

## Cómo repetirlo

```powershell
# modelo local compatible con la API de OpenAI (ver README): AGENTE_LLM_URL y AGENTE_LLM_MODELO
python -m agente_energia.evaluacion --repeticiones 3 --repeticiones-modelo-solo 1 --salida salidas/evaluacion
```

Escribe `resultados.json` y `tabla.md`. `--repeticiones-modelo-solo 0` omite el sistema más lento. En `resultados.json`,
`muestras_invalidas` guarda el final de las respuestas sin lista legible, para ver qué escribió el modelo.

## Modo sin mediciones (solo recibos): qué se midió y qué no

`python scripts/evaluar_recibos.py` (sin modelo de lenguaje) escribe `resultados_recibos.json`. Mide lo que encuentran las reglas
deterministas sobre recibos sintéticos con verdad conocida, no lo que redacta el modelo:

| Qué se probó | Resultado |
|---|---|
| Cuatro anomalías inyectadas (consumo +45 %, precio x2,5, recibo que no cuadra, reactiva sostenida), 200 corridas | 800 de 800 encontradas, 0 falsas: precisión 100 %, recall 100 % |
| Recibos normales (200 locales de 12 meses, energía en soles y en dólares) | 0 falsas alarmas |
| Sensibilidad al tamaño del salto de consumo | +20 % → 0 %; +25 % → 7 %; +35 % → 95 %; +45 % o más → 100 % |

Léelo con estas reservas: **(1)** las reglas y el generador comparten el criterio (el de la organización: más de 30 % sobre el mes
anterior), así que esto prueba que el código hace lo que dice, no que ese criterio sea el mejor; **(2)** el ruido normal del
generador es de ±3 % por mes y un local real varía más, de modo que con datos reales habrá más avisos de los que importan (el
umbral es configurable en `recibos/hallazgos.py`); **(3)** no hay una tanda con el modelo de lenguaje en este modo comparable a
las 18 corridas del modo con mediciones: lo que sí está probado es que el verificador de cifras acepta lo que sale de estas
herramientas y rechaza lo inventado o con otro alcance (`tests/test_agente_recibos.py`, `tests/test_web_recibos.py`).
