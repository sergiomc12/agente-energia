# Evaluación: agente con herramientas frente al modelo solo y a una línea base

Todo lo de esta carpeta sale de `python -m agente_energia.evaluacion`: locales **sintéticos** con anomalías inyectadas
de verdad conocida que ningún sistema ve. Los archivos `*.json` son los resultados tal cual los escribió el arnés.

## Resultado principal

| Sistema | Corridas | Precisión | Recall | F1 | Hallazgos inventados | Tiempo medio | Tokens de entrada | Informes aprobados | Cifras respaldadas |
|---|---|---|---|---|---|---|---|---|---|
| Línea base estadística (detectores sin modelo) | 6 | 100,0 % | 100,0 % | 100,0 % | 0 | 0,13 s | 0 | n/a | n/a |
| Modelo solo, sin herramientas | 6 | 54,5 % | 75,0 % | 63,2 % | 15 | 560,19 s | 51.958 | n/a | n/a |
| Agente con herramientas | 18 | 100,0 % | 94,4 % | 97,1 % | 0 | 86,31 s | 18.123 | 88,9 % | 100,0 % |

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

## Todas las tandas, también las que no favorecen

| Sistema | Corridas | Precisión | Recall | F1 | Hallazgos inventados | Tiempo medio | Tokens de entrada | Informes aprobados | Cifras respaldadas |
|---|---|---|---|---|---|---|---|---|---|
| Tanda 3 · agente (tope de 3 000 tokens) | 12 | 100,0 % | 100,0 % | 100,0 % | 0 | 95,89 s | 16.928 | 83,3 % | 100,0 % |
| Tanda 3 · modelo solo (tope de 3 000 tokens) | 12 | 54,8 % | 70,8 % | 61,8 % | 28 | 447,79 s | 51.958 | n/a | n/a |
| Tanda 4 · agente (tope de 8 000 tokens) | 6 | 100,0 % | 66,7 % | 80,0 % | 0 | 74,02 s | 18.697 | 100,0 % | 100,0 % |
| Tanda 4 · modelo solo (tope de 8 000 tokens) | 6 | 54,5 % | 75,0 % | 63,2 % | 15 | 560,19 s | 51.958 | n/a | n/a |
| Tanda 5 · agente (tope de 8 000 tokens) | 18 | 100,0 % | 94,4 % | 97,1 % | 0 | 86,31 s | 18.123 | 88,9 % | 100,0 % |
| Dos locales del modelo solo repetidos con 8 000 | 2 | 66,7 % | 75,0 % | 70,6 % | 3 | 596,98 s | 51.960 | n/a | n/a |

La tanda 4 dejó al agente en 66,7 % de recall porque en 2 de sus 6 corridas faltó la lista JSON;
la tanda 3 lo dejó en 100,0 %. Se publican las tres porque son el mismo experimento con otra suerte
del modelo, no tres experimentos distintos.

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
