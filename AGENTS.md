# agente-energia — guía para quien trabaje en este repo

Proyecto del hackathon HACK[CIS] UNI 2026 (track IA & Energía). Este archivo es la guía y el índice; el README explica el producto.

## Reglas que no se negocian

1. **Ningún dato de terceros en el repo.** El cliente entrega datos de un cliente real. Viven fuera del repo y se leen desde `AGENTE_DATOS_DIR`. El `.gitignore` bloquea `datos_cliente/`, `*.dwg`, `*.dxf`, `*.pkl` y `.env`. Ejemplos, pruebas y capturas usan solo datos sintéticos o anonimizados: **sin el nombre del cliente ni cifras de sus facturas**.
2. **El modelo de lenguaje no calcula.** Las cifras salen de herramientas deterministas con pruebas. Lo que no se puede determinar se declara «no determinable».
3. **Una funcionalidad existe cuando su prueba pasa.** `feature_list.json` + `scripts/verificar.py`; nadie marca nada a mano.
4. **Pruebas primero** (rojo, verde, refactor) y cobertura de al menos 80 %.
5. **Errores accionables:** todo mensaje de error lleva `ERROR` (qué pasó), `WHY` (por qué importa) y `FIX` (qué hacer).
6. **Inmutabilidad:** las funciones devuelven datos nuevos y no modifican sus entradas.
7. **El jurado probará con otros locales y datos propios.** Nada se codifica para el local de los datos de ejemplo: las unidades, el esquema, la jerarquía de medidores y los factores de escala se **infieren y validan** (F13, F14, F15), y lo que no se pueda determinar se declara «no determinable» en lugar de adivinar. Las convenciones de abajo se validaron con un solo local: son valores por defecto configurables, no verdades universales. Un extractor escrito a mano para un plano (como el de los cuadros de alimentadores) sirve de prototipo, no de producto.

## Estructura

```
src/agente_energia/
├── errores.py            # ErrorDatos: errores con formato ERROR / WHY / FIX
├── cadencia.py           # inferir_cadencia: cada cuántos minutos hay una lectura (1, 5, 15, 60...)
├── modelos.py            # Hallazgo (pydantic): lo que una herramienta encontró + su evidencia
├── datos/
│   ├── esquema.py        # contrato del CSV, nombres canónicos, unidades por familia de aparato
│   ├── unidades.py       # inferir_unidades: escala de P, Q y contador con física (V·I, reactiva/activa, integral)
│   └── carga.py          # cargar_csv / normalizar: unidades inferidas, falsos ceros, duplicados
├── herramientas/
│   ├── energia.py        # incrementos de contador, energía por periodo, hora punta, demanda 15 min
│   ├── calidad.py        # huecos, lecturas físicamente imposibles y fases muertas (mínimos según la cadencia)
│   └── conciliacion.py   # conciliar contra la factura (modelos de 0, 1 o k factores) y ganancia padre-hijos
└── sintetico/generador.py  # datos sintéticos multi-sede con verdad conocida
tests/                    # una prueba por módulo, archivos *_casos_limite / *_robustez, integridad de feature_list.json
scripts/verificar.py      # estado de las funcionalidades (reintenta si el intérprete aborta, ver Entorno)
```

## Convenciones del dominio (validadas con datos reales del cliente)

- **Unidades mezcladas por aparato, y se INFIEREN.** En los datos de ejemplo los analizadores «4000A» dan la potencia activa en **MW** y la reactiva en **kvar**, y los «600A Pinza» la activa en **kW** y la reactiva en **var**. Pero otro local puede traer otras: `datos/unidades.py` las infiere con física para cada tipo de aparato (potencia dividida entre raíz(3)·V·I debe dar un factor de potencia plausible; la relación reactiva/activa, una tan φ plausible; el avance del contador, la integral de la potencia) y devuelve la **confianza** y la evidencia. La regla por nombre de `datos/esquema.py` solo es el respaldo cuando los datos no alcanzan, y el cargador **avisa** (`ReporteCarga.advertencias`) si la regla y los datos discrepan, si solo se usó la regla o si la confianza no es «alta». Si nada cuadra, se declara «no determinable» y se falla con un error accionable.
  - **La reactiva se verifica aparte** (`UnidadesInferidas.q_decision`). La tan φ propone una escala, pero con una reactiva despreciable (o un factor de potencia mayor de ~0,95) otra escala también «cuadra», así que solo es `"fisica"` si la potencia aparente √(P²+Q²) cuadra con V·I para esa escala y para ninguna otra. Si no (`prior_tan_phi`, `no_determinable`, `sin_datos`) y el aparato tiene regla por nombre, **manda la regla** y se avisa; sin regla, se conserva lo inferido con confianza «media».
  - **Contadores:** el activo y el reactivo tienen escala propia (`contador_a_kwh`, `contador_reactivo_a_kvarh`). La integral de la potencia limita cada paso a max(2 min, 2 cadencias). Un contador en Wh o MWh baja la confianza a «media» (poco habitual).
  - **Otras comprobaciones:** un punto que cuadraría con otra escala (x1000 o ÷1000) baja la confianza (`evidencia["puntos_discrepantes"]`; una relación solo algo fuera de lo normal es una lectura anómala, no otra escala); una tensión mediana fuera de 100 V a 40 kV (¿kV?) es «no determinable»; el umbral de carga es relativo al local (20 % del percentil 90 de la corriente, entre 1 y 20 A) para que un local pequeño no quede sin evaluar.
- **Falso cero:** una fila con el contador de energía en cero (cuando el punto normalmente tiene un valor mayor) es un dato perdido, no un reinicio ni un consumo nulo. Se marca como NaN; el contador acumulado recupera la energía a la fila siguiente.
- **Contadores:** la energía se calcula por **incrementos** del contador acumulado, nunca como último menos primero. Las lecturas aisladas que rompen la monotonía y regresan (picos) se descartan (`quitar_glitches`); un descenso que se mantiene es un reinicio real. `energia_por_periodo` además limita cada incremento a 3 veces la potencia máxima del punto por el tiempo transcurrido.
- **Huecos del contador:** la energía de un hueco se **reparte de forma uniforme** entre sus minutos (`incrementos_por_minuto`). Atribuirla a la fila posterior al hueco sesga el reparto punta / fuera de punta; `energia_hp_hfp` se niega a trabajar con incrementos que tengan huecos.
- **Demanda de 15 min:** se etiqueta con el **final** del intervalo, igual que la factura. `demanda_maxima` informa cuántos intervalos se descartaron por falta de lecturas (el pico podría estar subestimado).
- **Hora punta:** lunes a sábado de 18:00 a 23:00, **excluyendo los feriados nacionales** (la factura los cobra como fuera de punta; `CALENDARIO_2026`). Con esa regla la participación de energía en punta coincide con las facturas de un local real. Para otro año hay que dar otra lista de feriados.
- **Lecturas imposibles:** se compara la potencia **aparente medida √(kW²+kvar²)** con la calculada con V e I, **por día**, no con la mediana de todo el periodo (un error de un solo día quedaría oculto) y no solo los kW (con factor de potencia bajo, kW/kVA se ve normal aunque la corriente esté mal medida). Un punto sin lecturas evaluables es «no determinable» (`puntos_no_determinables`) y nunca debe presentarse como sano.
- **Fases muertas:** `hallazgos_fase_muerta` detecta una fase con menos del 30 % de la mediana de las tres mientras las otras llevan carga (no cuenta la corriente fantasma de una sola fase con el equipo parado). Con ella, la potencia aparente calculada sale baja y los kW pueden estar subestimados.
- **Cadencia de muestreo, también inferida** (`cadencia.inferir_cadencia`, en `ReporteCarga.cadencia_min`; usa el percentil 25 de los pasos entre marcas, porque con más de la mitad de las lecturas ausentes la mediana ya sería un hueco): otro local puede traer datos cada 5, 15 o 60 minutos. Los detectores de `calidad.py` piden como mínimo una hora de lecturas válidas (`filas_minimas`: 60 a un minuto, 4 a 15 minutos o más). `demanda_15min` exige dos tercios de las lecturas esperadas según la cadencia (10 con datos de un minuto, 2 con datos de cinco) y se niega a calcular la demanda con cadencia mayor de 15 min. En los datos de ejemplo, los analizadores de 4000 A muestrean cada ~62 s, así que falta una etiqueta de minuto cada ~31 min. `resumen_huecos` separa esos huecos de un minuto (no son pérdida de datos) de las pérdidas reales (`minutos_perdidos`, huecos de 2 min o más). Sumar kW/60 por fila subestima la energía ~3 %: usar los contadores.
- **Plausibilidad:** una tensión más de 25 % fuera de la mediana de su punto es un valor copiado de otra columna y se marca como faltante (`valores_implausibles` en el reporte de carga).
- **Datos ilegibles:** fechas que no sean `AAAA-MM-DD HH:MM`, números ilegibles en más del 1 % de las filas (¿decimales con coma?), puntos sin nombre o un mismo punto con más de un tablero o dispositivo detienen la carga con un `ErrorDatos`. Un periodo sin ninguna lectura válida da NaN, nunca 0.
- **El general debería sumar más que sus hijos, y no siempre lo hace:** un medidor general ve carga que ningún submedidor ve, así que si un padre marca menos que sus hijos medidos el padre está mal calibrado (no hay «carga sin medir» que lo explique). Nunca presentar la suma de submedidores como el total del local, ni sumar medidores que están uno aguas abajo del otro.
- **El total del local se concilia contra la factura, no se da por la suma de los medidores.** En el local de ejemplo del cliente, `factura ≈ A + f × B` con un factor f > 1 (el medidor general B marca aproximadamente la mitad, y un tercer general cuelga de B y no se suma) reproduce energía, demanda y participación en punta, pero **f solo se conoce con una incertidumbre de pocos por ciento**: la energía mensual y la demanda máxima de 15 min no piden exactamente el mismo f. El error de validación de `conciliar` mide solo la consistencia mensual de UNA magnitud; por eso todo factor `con_factor` lleva la advertencia de contrastarlo con otra magnitud. Cualquier factor de escala se declara como **estimado**, con su evidencia y su causa probable sin verificar. `herramientas/conciliacion.py` lo estima de dos formas independientes: `conciliar` ajusta factores contra la factura mensual (compara «sin factores», «factor común», «solo X desviado» —un parámetro, para aislar un único medidor— y, solo con al menos k + 2 meses y medidores distinguibles, «factor por medidor», con validación dejando un mes fuera; elige el más simple que cuadra). Avisa si un factor es implausible (suele indicar carga contada dos veces; también si el ajuste libre lo revela aunque gane un modelo simple), si varias explicaciones ajustan igual con factores distintos, si un mes es atípico (`residuos_pct`), si la factura parece desfasada un mes y qué meses se usaron o descartaron (`meses_usados`, `meses_descartados`). `factor_perdidas` se exige entre 0,95 y 1,15. `estimar_ganancia_padre` mide cuánto de la variación de los hijos aparece en el padre (ganancia 1 = bien calibrado; ~0,5 = marca la mitad), sin usar la factura, y decide con el intervalo de confianza: «consistente» solo si todo el intervalo está en 1 ± 0,10, «padre_subestima» si queda por debajo de 0,90, «padre_mayor_que_hijos» si queda por encima de 1,10 (puede ser carga sin medir, no mala calibración) y «no_determinable» con su `motivo` en otro caso; cada medidor promedia sus propias lecturas y su mínimo diario depende de su cadencia. Limitación: ninguna de las dos decide por sí sola la topología (qué medidor cuelga de cuál); eso viene del unifilar (F15) o de quien conozca la instalación.

## Cómo trabajar

```powershell
python -m pip install -e ".[dev]"
python scripts/verificar.py --calidad
```

### Entorno: abortos nativos intermitentes de pandas

En la máquina de desarrollo (Windows) la suite se cae a veces con `access violation` (código `0xC0000005`, o `0xC0000409`) dentro de pandas, sobre todo al operar con fechas parseadas desde texto (`DataFrame.duplicated`, `groupby`). **No es un fallo del código del repo**: ocurre también en el commit anterior a F13/F14, con Python 3.14 (pandas 3.0.3, numpy 2.5.2) y con Python 3.11 (pandas 3.1.1), y se reproduce con un script de pandas puro de 20 líneas; con pandas 2.3.3 el script de 20 líneas baja de ~55 % a ~10 % de abortos, y **la suite completa del repo dio 12 de 12 corridas verdes sin ningún aborto** (Python 3.11, pandas 2.3.3, numpy 2.2.6). Por eso `pyproject.toml` fija `pandas>=2.2,<3` y el entorno recomendado es un venv de Python 3.11 con `uv venv --python 3.11` y `uv pip install -e ".[dev]"` (en el equipo del autor: `.venv`). `scripts/verificar.py` sigue distinguiendo ese abort de una prueba fallida (pytest solo devuelve 0 a 5) y reintenta hasta tres veces; si una corrida manual de `pytest` aborta sin un `FAILED`, repetirla. Sigue sin explicarse la causa de fondo (pandas 3 con fechas parseadas desde texto): conviene revisar la memoria del equipo antes de grabar la demo.

Commits con el formato `tipo: descripción` (feat, fix, refactor, docs, test, chore).
