# agente-energia — guía para quien trabaje en este repo

Proyecto del hackathon HACK[CIS] UNI 2026 (track IA & Energía). Este archivo es la guía y el índice; el README explica el producto.

## Reglas que no se negocian

1. **Ningún dato de terceros en el repo.** Los datos de un cliente real viven fuera del repo y se leen desde `AGENTE_DATOS_DIR`. El `.gitignore` bloquea `datos_cliente/`, `*.dwg`, `*.dxf`, `*.pkl` y `.env`. Ejemplos, pruebas y capturas usan solo datos sintéticos o anonimizados: **sin el nombre del cliente ni cifras de sus facturas**.
2. **El modelo de lenguaje no calcula.** Las cifras salen de herramientas deterministas con pruebas. Lo que no se puede determinar se declara «no determinable».
3. **Una funcionalidad existe cuando su prueba pasa.** `feature_list.json` + `scripts/verificar.py`; nadie marca nada a mano.
4. **Pruebas primero** (rojo, verde, refactor) y cobertura de al menos 80 %.
5. **Errores accionables:** todo mensaje de error lleva `ERROR` (qué pasó), `WHY` (por qué importa) y `FIX` (qué hacer).
6. **Inmutabilidad:** las funciones devuelven datos nuevos y no modifican sus entradas.
7. **El jurado probará con otros locales y datos propios.** Nada se codifica para el local de los datos de ejemplo: las unidades, el esquema, la jerarquía de medidores y los factores de escala se **infieren y validan** (F13, F14, F15), y lo que no se pueda determinar se declara «no determinable» en lugar de adivinar. Las convenciones de abajo se validaron con un solo local: son valores por defecto configurables, no verdades universales. Un extractor escrito a mano para un plano (como el de los cuadros de alimentadores) sirve de prototipo, no de producto.

## Estructura

```
src/agente_energia/
├── errores.py, cadencia.py, formato.py, modelos.py   # ErrorDatos (ERROR/WHY/FIX), cadencia, formato es-PE, Hallazgo
├── datos/                    # carga y esquema del CSV de otros locales
│   ├── esquema.py, sinonimos.py     # encabezados con sinónimos (es/en), unidades en el encabezado
│   ├── tiempo.py, lectura.py        # marca de tiempo única o doble, separador, decimal y codificación
│   ├── unidades.py, unidades_declaradas.py   # escalas inferidas con física frente a las declaradas
│   └── carga.py                     # cargar_csv / normalizar
├── herramientas/             # cálculos deterministas (el modelo nunca calcula)
│   ├── energia.py, calidad.py, conciliacion.py
│   ├── anomalias*.py                # consumo nocturno, pico en punta, contador plano, desviación sostenida
│   ├── reactiva*.py                 # exceso, origen, banco de condensadores, simulador
│   └── ahorro.py                    # Tarifa (sin precios por defecto) y ahorro en soles con y sin IGV
├── recibos/                  # PDF -> JSON validado con reconciliación aritmética y verificación de citas
├── agente/                   # el agente
│   ├── cliente.py, mensajes.py      # cliente OpenAI-compatible (http/https, sin redirecciones, sin proxies si es local)
│   ├── registro.py, bucle.py        # herramientas validadas, presupuestos, llamadas repetidas, traza
│   ├── cifras.py, verificador.py    # cifras con unidad -> fuente, familia de unidad, alcance (año, mes, evento)
│   ├── revisor.py, flujo.py         # revisor con contexto limpio y flujo con una ronda de corrección
│   ├── contexto.py, salidas.py, catalogo.py, catalogo_acciones.py, prompts.py, traza.py
├── web/                      # servidor local sin dependencias, página con panel de Evidencia
├── evaluacion/               # emparejador, tres sistemas comparables y arnés (python -m agente_energia.evaluacion)
└── sintetico/generador.py    # datos sintéticos multi-sede con verdad conocida
tests/                        # una prueba por módulo, archivos *_casos_limite / *_robustez / *_endurecimiento
scripts/verificar.py          # estado de las funcionalidades (reintenta si el entorno falla, ver Entorno)
```

## Convenciones del dominio (validadas con datos de un local real)

- **Unidades mezcladas por aparato, y se INFIEREN.** En los datos de ejemplo los analizadores «4000A» dan la potencia activa en **MW** y la reactiva en **kvar**, y los «600A Pinza» la activa en **kW** y la reactiva en **var**. Pero otro local puede traer otras: `datos/unidades.py` las infiere con física para cada tipo de aparato (potencia dividida entre raíz(3)·V·I debe dar un factor de potencia plausible; la relación reactiva/activa, una tan φ plausible; el avance del contador, la integral de la potencia) y devuelve la **confianza** y la evidencia. La regla por nombre de `datos/esquema.py` solo es el respaldo cuando los datos no alcanzan, y el cargador **avisa** (`ReporteCarga.advertencias`) si la regla y los datos discrepan, si solo se usó la regla o si la confianza no es «alta». Si nada cuadra, se declara «no determinable» y se falla con un error accionable.
  - **La reactiva se verifica aparte** (`UnidadesInferidas.q_decision`). La tan φ propone una escala, pero con una reactiva despreciable (o un factor de potencia mayor de ~0,95) otra escala también «cuadra», así que solo es `"fisica"` si la potencia aparente √(P²+Q²) cuadra con V·I para esa escala y para ninguna otra. Si no (`prior_tan_phi`, `no_determinable`, `sin_datos`) y el aparato tiene regla por nombre, la regla manda **solo si es creíble**: su escala de potencia no debe estar ya refutada por los datos y, si la física propuso una escala con tan φ plausible, la regla debe dar también una tan φ plausible. Si no, se conserva lo inferido (el error máximo es una tan φ de ~0,02 a 0,05, mientras que ceder a una regla equivocada podría perder mil veces la reactiva), con confianza «media» y un aviso. Cuando la escala viene de la regla queda en `evidencia["fuente_reactiva"]`.
  - **Contadores:** el activo y el reactivo tienen escala propia (`contador_a_kwh`, `contador_reactivo_a_kvarh`). La integral de la potencia limita cada paso a max(2 min, 2 cadencias) y se **extrapola** al tiempo total que recorre el contador (el contador avanza también en los huecos): sin eso, con muchos datos perdidos un contador en Wh se daba por kWh. Un contador en Wh o MWh baja la confianza a «media» (poco habitual).
  - **Otras comprobaciones:** un punto que cuadraría con otra escala (x1000 o ÷1000) baja la confianza (`evidencia["puntos_discrepantes"]`; una relación solo algo fuera de lo normal es una lectura anómala, no otra escala); una tensión mediana fuera de 100 V a 40 kV (¿kV?) es «no determinable»; el umbral de carga **de la inferencia de unidades** es relativo al local (20 % del percentil 90 de la corriente, entre 1 y 20 A) para que un local pequeño pueda inferirse; los detectores de `calidad.py` en cambio usan 20 A fijos a propósito (con transformadores de corriente grandes la medida a poca carga pierde exactitud y daría falsas alarmas) y aceptan `corriente_min` para un local pequeño.
- **Falso cero:** una fila con el contador de energía en cero (cuando el punto normalmente tiene un valor mayor) es un dato perdido, no un reinicio ni un consumo nulo. Se marca como NaN; el contador acumulado recupera la energía a la fila siguiente.
- **Contadores:** la energía se calcula por **incrementos** del contador acumulado, nunca como último menos primero. Las lecturas aisladas que rompen la monotonía y regresan (picos) se descartan (`quitar_glitches`); un descenso que se mantiene es un reinicio real. `energia_por_periodo` además limita cada incremento a 3 veces la potencia máxima del punto por el tiempo transcurrido.
- **Huecos del contador:** la energía de un hueco se **reparte de forma uniforme** entre sus minutos (`incrementos_por_minuto`). Atribuirla a la fila posterior al hueco sesga el reparto punta / fuera de punta; `energia_hp_hfp` se niega a trabajar con incrementos que tengan huecos.
- **Demanda de 15 min:** se etiqueta con el **final** del intervalo, igual que la factura. `demanda_maxima` informa cuántos intervalos se descartaron por falta de lecturas (el pico podría estar subestimado).
- **Hora punta:** lunes a sábado de 18:00 a 23:00, **excluyendo los feriados nacionales** (la factura los cobra como fuera de punta; `CALENDARIO_2026`). Con esa regla la participación de energía en punta coincide con las facturas de un local real. Para otro año hay que dar otra lista de feriados.
- **Lecturas imposibles:** se compara la potencia **aparente medida √(kW²+kvar²)** con la calculada con V e I, **por día**, no con la mediana de todo el periodo (un error de un solo día quedaría oculto) y no solo los kW (con factor de potencia bajo, kW/kVA se ve normal aunque la corriente esté mal medida). Un punto en el que **ningún día** reúne las lecturas evaluables necesarias es «no determinable» (`puntos_no_determinables`) y nunca debe presentarse como sano: una carga intermitente que marcha 30 min al día no llega a una hora de lecturas y antes salía «sana». El mínimo (`filas_minimas`) es una hora de datos **del propio punto** según SU cadencia (60 a un minuto, 4 a 15 minutos o más): con puntos de 1 y de 60 minutos juntos, un mínimo único dejaba a los lentos fuera de toda evaluación. Donde falta la reactiva se compara solo la activa (cota inferior de la aparente).
- **Fases muertas:** `hallazgos_fase_muerta` detecta una fase con menos del 30 % de la mediana de las tres mientras las otras llevan carga (no cuenta la corriente fantasma de una sola fase con el equipo parado). Con ella, la potencia aparente calculada sale baja y los kW pueden estar subestimados.
- **Cadencia de muestreo, también inferida** (`cadencia.inferir_cadencia`, en `ReporteCarga.cadencia_min`; usa el percentil 25 de los pasos entre marcas, porque con más de la mitad de las lecturas ausentes la mediana ya sería un hueco): otro local puede traer datos cada 5, 15 o 60 minutos. Si los puntos miden con cadencias muy distintas (el más lento más de 2 veces el más rápido), la carga lo **avisa**: `cadencia_min` del reporte es la cadencia más frecuente (nunca un promedio) y los detectores de `calidad.py` usan la de cada punto. Una muestra ausente solo se tolera como artefacto de cadencia (etiquetas de minuto salteadas) si la cadencia es de 1 a 2 min y esos huecos son menos del 5 % de los pasos; con cadencias de 5 min o más, o con mucha pérdida al azar, cada muestra ausente cuenta como pérdida real (`resumen_huecos`). `demanda_15min` exige dos tercios de las lecturas esperadas según la cadencia (10 con datos de un minuto, 2 con datos de cinco) y se niega a calcular la demanda con cadencia mayor de 15 min. Un analizador que muestrea cada ~62 s deja una etiqueta de minuto sin fila cada ~31 min. `resumen_huecos` separa esos huecos de un minuto (no son pérdida de datos) de las pérdidas reales (`minutos_perdidos`, huecos de 2 min o más). Sumar kW/60 por fila subestima la energía ~3 %: usar los contadores.
- **Plausibilidad:** una tensión más de 25 % fuera de la mediana de su punto es un valor copiado de otra columna y se marca como faltante (`valores_implausibles` en el reporte de carga).
- **Datos ilegibles:** fechas que no sean `AAAA-MM-DD HH:MM`, números ilegibles en más del 1 % de las filas (¿decimales con coma?), puntos sin nombre o un mismo punto con más de un tablero o dispositivo detienen la carga con un `ErrorDatos`. Un periodo sin ninguna lectura válida da NaN, nunca 0.
- **El general debería sumar más que sus hijos, y no siempre lo hace:** un medidor general ve carga que ningún submedidor ve, así que si un padre marca menos que sus hijos medidos el padre está mal calibrado (no hay «carga sin medir» que lo explique). Nunca presentar la suma de submedidores como el total del local, ni sumar medidores que están uno aguas abajo del otro.
- **El total del local se concilia contra la factura, no se da por la suma de los medidores.** Un medidor general puede marcar solo una fracción de lo real (por ejemplo, por una relación de transformador de corriente mal programada): entonces `factura ≈ A + f × B` con un único factor f reproduce la energía, la demanda y la participación en punta. Pero **f solo se conoce con una incertidumbre de pocos por ciento**: la energía mensual y la demanda máxima de 15 min no piden exactamente el mismo f, y la razón de transformadores que lo explicaría cae dentro de esa incertidumbre, no la elimina. El error de validación de `conciliar` mide solo la consistencia mensual de UNA magnitud; por eso todo factor `con_factor` lleva la advertencia de contrastarlo con otra magnitud. Cualquier factor de escala se declara como **estimado**, con su evidencia y su causa probable sin verificar. `herramientas/conciliacion.py` lo estima de dos formas independientes: `conciliar` ajusta factores contra la factura mensual (compara «sin factores», «factor común», «solo X desviado» —un parámetro, para aislar un único medidor— y, solo con al menos k + 2 meses y medidores distinguibles, «factor por medidor», con validación dejando un mes fuera; elige el más simple que cuadra). Avisa si un factor es implausible (suele indicar carga contada dos veces; también si el ajuste libre lo revela aunque gane un modelo simple), si varias explicaciones ajustan igual con factores distintos, si un mes es atípico (`residuos_pct`), si la factura parece desfasada un mes y qué meses se usaron o descartaron (`meses_usados`, `meses_descartados`). `factor_perdidas` se exige entre 0,95 y 1,15. `estimar_ganancia_padre` mide cuánto de la variación de los hijos aparece en el padre (ganancia 1 = bien calibrado; ~0,5 = marca la mitad), sin usar la factura, y decide con un intervalo **robusto a la autocorrelación** (Newey-West con al menos 7 rezagos y un valor crítico de Student con los días independientes equivalentes; si equivalen a menos de 10, «no_determinable»): con el error estándar ordinario un padre bien calibrado salía «descalibrado» en el 13-18 % de las simulaciones con días autocorrelacionados, y ahora en 1-6 %. Valida los hijos (sin repetidos, sin el padre entre ellos, no vacíos) y decide así: «consistente» solo si todo el intervalo está en 1 ± 0,10, «padre_subestima» si queda por debajo de 0,90, «padre_mayor_que_hijos» si queda por encima de 1,10 (puede ser carga sin medir, no mala calibración) y «no_determinable» con su `motivo` en otro caso; cada medidor promedia sus propias lecturas y su mínimo diario depende de su cadencia. Limitaciones: ninguna de las dos decide por sí sola la topología (qué medidor cuelga de cuál); eso viene del unifilar (F15) o de quien conozca la instalación. Y `conciliar` solo modela «ningún medidor desviado», «un factor común» o «uno solo desviado» (más el ajuste libre con meses de sobra): con DOS medidores desviados a la vez **no recupera los factores** (0 de 150 simulaciones con 8 a 12 meses y 1 a 7 % de ruido): con energías mensuales casi constantes los medidores son colineales, el ajuste libre queda excluido y el modelo de un parámetro atribuye mal. En esas simulaciones siempre avisó (colinealidad o varias explicaciones, además del aviso genérico de contrastar con otra magnitud), pero el factor elegido es incorrecto: no usarlo para dinero. Un medidor con energía cero todos los meses se avisa y queda fuera del ajuste libre.

## El agente: qué garantiza y qué no

- **Garantías (código, no prompt):** toda cifra con unidad del informe debe poder rastrearse a lo que una herramienta
  devolvió *y que el modelo vio*. La fuente es una hoja numérica con la misma familia de unidad (la unidad va en el
  nombre de la clave: `kwh_en_punta`, `soles_mes`) y el mismo valor al redondearlo como se escribió; sin holguras
  relativas. Si el informe dice «al año» o «al mes» junto a una cifra, la fuente debe tener ese alcance: un monto del
  periodo no respalda uno anual. Todo hallazgo de gravedad alta debe aparecer nombrado. Un informe vacío, cortado por
  el límite de tokens o de más de 30 000 caracteres no se aprueba.
- **Revisor:** otro prompt con contexto limpio (con `AGENTE_REVISOR_MODELO` puede ser otro modelo; por defecto es el
  mismo con contexto limpio, y eso es menos independiente). Recibe el informe y la evidencia como datos entre marcas
  aleatorias. Su aprobación nunca pasa por encima de la compuerta determinista de cifras y omisiones.
- **Lo que NO garantiza:** que la frase diga lo correcto con una cifra correcta. Una cifra puede existir y estar
  atada a la magnitud equivocada (el año y el mes se vigilan; otras confusiones, no). Por eso las frases de ahorro las
  escribe el código (`frase_de_ahorro`) y el modelo solo las copia. Solo se verifican cifras con unidad reconocida.
- **Salida de las herramientas:** JSON siempre válido; si no cabe, se recorta por estructura y se declara
  (`_recortado`). El panel muestra lo que el modelo vio, no el contenido completo.
- **Datos fuera de la máquina:** el cliente avisa al arrancar si el modelo no es local. Las trazas
  (`--trazas carpeta`) guardan en claro lo que devolvieron las herramientas: la carpeta va fuera del repo.
- **Puertos:** el modelo local por defecto espera en `127.0.0.1:8000`; si está ocupado, definir `AGENTE_LLM_URL`.

## Evaluación (F12): cómo leerla

`python -m agente_energia.evaluacion` compara tres sistemas contra anomalías inyectadas cuya verdad ningún sistema ve.
Léela con estas reservas, que están en el código y no son opcionales:

- **La línea base no es una prueba independiente.** Sus reglas son las mismas que el agente tiene como herramientas, y se
  afinaron contra el mismo generador sintético: que saque 100 % dice que el generador y los detectores coinciden, no que
  detecte bien en un local real. El agente no puede superar a su propia herramienta; lo que añade es la explicación en
  lenguaje de negocio y la verificación de cifras. Su recall mide cuánto de lo que halló la herramienta llega al informe.
- **El LLM solo recibe la tabla por punto.** La tabla horaria de todo el local (~45 000 tokens) hace que el servidor
  local devuelva HTTP 500 (medido con Qwen3.5-9B: 20 000 caracteres responden, 32 000 fallan), así que se manda un
  punto a la vez (`MAX_CHARS_POR_PEDIDO`) y no puede cruzar un medidor con otro. Si falla un tramo falla la corrida
  entera. Con otro servidor o modelo de más contexto esa comparación cambia: no extrapolar.
- **Una corrida fallida suma sus anomalías como no encontradas.** Si fallan TODAS las de un sistema, sus métricas salen
  `n/a` y `sin_resultados: true` en el JSON, porque un 0 % diría que el modelo no encontró nada cuando nunca analizó.
- **El mismo evento visto por el medidor general se cuenta aparte** (`aguas_arriba`), no como falso positivo ni acierto.
- **Antes de creerse un 0 %, mira qué dijo el modelo.** La primera tanda dio 0 aciertos de 48 al modelo solo porque la
  tabla traía «mes-día hora» sin año: el modelo ubicaba bien el tipo, el punto y la hora, pero fechaba en 2024 o 2025 y
  el emparejador lo descartaba. Cada fila lleva ahora el año (`resumenes_por_punto`), con prueba. Un resultado extremo
  de un sistema comparado suele ser un defecto del arnés.
- **El tope de tokens importa.** El modelo local escribe su razonamiento dentro de la respuesta y deja la lista JSON al
  final. Medido: con 1 500 tokens se cortaron 10 de 48 respuestas del modelo solo y 1 de 12 del agente; con 3 000, 4 de
  12 del modelo solo (dos locales); con 8 000 ninguna. Repetidos con 8 000, esos dos locales pasaron de ilegibles a 67 % de
  precisión y 75 % de recall. `--max-tokens` (8 000 por defecto) se aplica igual al modelo solo, al agente y al revisor.
  El producto (la interfaz) conserva su propio tope. Una respuesta cortada puntúa como «sin hallazgos»: castiga al modelo
  por el tope y no por su razonamiento.
- **El modelo es intermitente.** Con una repetición por caso, el agente dejó sin lista JSON legible 2 de 6 informes y
  en otra tanda de 6 ninguno. `muestras_invalidas` en `resultados.json` guarda el final de esas respuestas para ver qué
  pasó. Con 6 locales las diferencias de pocos puntos no son significativas. Las repeticiones aportan poco: en los dos
  pares de repeticiones que quedaron guardados, el modelo solo dio exactamente el mismo texto, así que el número de casos
  independientes es el de locales, no el de corridas.

## Cómo trabajar

```powershell
python -m pip install -e ".[dev]"
python scripts/verificar.py --calidad
python -m agente_energia.web --demo        # interfaz con datos sintéticos y tarifa de ejemplo
python -m agente_energia.evaluacion        # línea base, LLM solo y agente contra anomalías de verdad conocida
```

### Entorno: abortos nativos intermitentes de pandas

En la máquina de desarrollo (Windows) la suite se cae a veces con `access violation` (código `0xC0000005`, o `0xC0000409`) dentro de pandas, sobre todo al operar con fechas parseadas desde texto (`DataFrame.duplicated`, `groupby`). **No es un fallo del código del repo**: ocurre también en el commit anterior a F13/F14, con Python 3.14 (pandas 3.0.3, numpy 2.5.2) y con Python 3.11 (pandas 3.1.1), y se reproduce con un script de pandas puro de 20 líneas; con pandas 2.3.3 el script de 20 líneas baja de ~55 % a ~10 % de abortos, y **la suite completa del repo dio 12 de 12 corridas verdes sin ningún aborto** (Python 3.11, pandas 2.3.3, numpy 2.2.6). Por eso `pyproject.toml` fija `pandas>=2.2,<3` y el entorno recomendado es un venv de Python 3.11 con `uv venv --python 3.11` y `uv pip install -e ".[dev]"` (el venv de trabajo del autor). `scripts/verificar.py` sigue distinguiendo ese abort de una prueba fallida (pytest solo devuelve 0 a 5) y reintenta hasta tres veces; si una corrida manual de `pytest` aborta sin un `FAILED`, repetirla. Sigue sin explicarse la causa de fondo (pandas 3 con fechas parseadas desde texto): conviene revisar la memoria del equipo antes de grabar la demo.

Commits con el formato `tipo: descripción` (feat, fix, refactor, docs, test, chore).
