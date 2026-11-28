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
├── modelos.py            # Hallazgo (pydantic): lo que una herramienta encontró + su evidencia
├── datos/
│   ├── esquema.py        # contrato del CSV, nombres canónicos, unidades por familia de aparato
│   └── carga.py          # cargar_csv / normalizar: unidades, falsos ceros, duplicados
├── herramientas/
│   ├── energia.py        # incrementos de contador, energía por periodo, hora punta, demanda 15 min
│   └── calidad.py        # huecos y lecturas físicamente imposibles
└── sintetico/generador.py  # datos sintéticos multi-sede con verdad conocida
tests/                    # una prueba por módulo + integridad de feature_list.json
scripts/verificar.py      # estado de las funcionalidades
```

## Convenciones del dominio (validadas con datos reales del cliente)

- **Unidades mezcladas por aparato.** En los analizadores «4000A» la potencia activa viene en **MW** y la reactiva en **kvar**; en los «600A Pinza», la activa en **kW** y la reactiva en **var**. Se normaliza todo a kW y kvar en `datos/esquema.py` (inferido de proporciones y cruzado con la potencia instalada del unifilar; el cliente aún debe confirmarlo).
- **Falso cero:** una fila con el contador de energía en cero (cuando el punto normalmente tiene un valor mayor) es un dato perdido, no un reinicio ni un consumo nulo. Se marca como NaN; el contador acumulado recupera la energía a la fila siguiente.
- **Contadores:** la energía se calcula por **incrementos** del contador acumulado, nunca como último menos primero. Las lecturas aisladas que rompen la monotonía y regresan (picos) se descartan (`quitar_glitches`); un descenso que se mantiene es un reinicio real. `energia_por_periodo` además limita cada incremento a 3 veces la potencia máxima del punto por el tiempo transcurrido.
- **Huecos del contador:** la energía de un hueco se **reparte de forma uniforme** entre sus minutos (`incrementos_por_minuto`). Atribuirla a la fila posterior al hueco sesga el reparto punta / fuera de punta; `energia_hp_hfp` se niega a trabajar con incrementos que tengan huecos.
- **Demanda de 15 min:** se etiqueta con el **final** del intervalo, igual que la factura. `demanda_maxima` informa cuántos intervalos se descartaron por falta de lecturas (el pico podría estar subestimado).
- **Hora punta:** lunes a sábado de 18:00 a 23:00, **excluyendo los feriados nacionales** (la factura los cobra como fuera de punta; `CALENDARIO_2026`). Con esa regla la participación de energía en punta coincide con las facturas de un local real. Para otro año hay que dar otra lista de feriados.
- **Lecturas imposibles:** se compara la potencia **aparente medida √(kW²+kvar²)** con la calculada con V e I, **por día**, no con la mediana de todo el periodo (un error de un solo día quedaría oculto) y no solo los kW (con factor de potencia bajo, kW/kVA se ve normal aunque la corriente esté mal medida). Un punto sin lecturas evaluables es «no determinable» (`puntos_no_determinables`) y nunca debe presentarse como sano.
- **Fases muertas:** `hallazgos_fase_muerta` detecta una fase con menos del 30 % de la mediana de las tres mientras las otras llevan carga (no cuenta la corriente fantasma de una sola fase con el equipo parado). Con ella, la potencia aparente calculada sale baja y los kW pueden estar subestimados.
- **Cadencia de muestreo:** los analizadores de 4000 A muestrean cada ~62 s, así que falta una etiqueta de minuto cada ~31 min. `resumen_huecos` separa esos huecos de un minuto (no son pérdida de datos) de las pérdidas reales (`minutos_perdidos`, huecos de 2 min o más). Sumar kW/60 por fila subestima la energía ~3 %: usar los contadores.
- **Plausibilidad:** una tensión más de 25 % fuera de la mediana de su punto es un valor copiado de otra columna y se marca como faltante (`valores_implausibles` en el reporte de carga).
- **Datos ilegibles:** fechas que no sean `AAAA-MM-DD HH:MM`, números ilegibles en más del 1 % de las filas (¿decimales con coma?), puntos sin nombre o un mismo punto con más de un tablero o dispositivo detienen la carga con un `ErrorDatos`. Un periodo sin ninguna lectura válida da NaN, nunca 0.
- **El general debería sumar más que sus hijos, y no siempre lo hace:** un medidor general ve carga que ningún submedidor ve, así que si un padre marca menos que sus hijos medidos el padre está mal calibrado (no hay «carga sin medir» que lo explique). Nunca presentar la suma de submedidores como el total del local, ni sumar medidores que están uno aguas abajo del otro.
- **El total del local se concilia contra la factura, no se da por la suma de los medidores.** En los datos del cliente, `factura ≈ Tablero 2 + f × Tablero 1` con un factor f > 1 (el medidor de Tablero 1 marca aproximadamente la mitad y Tablero E cuelga de Tablero 1) reproduce energía, demanda y participación en punta con errores de pocos por ciento. Cualquier factor de escala se declara como **estimado**, con su evidencia y su causa probable sin verificar (F13).

## Cómo trabajar

```powershell
python -m pip install -e ".[dev]"
python scripts/verificar.py --calidad
```

Commits con el formato `tipo: descripción` (feat, fix, refactor, docs, test, chore).
