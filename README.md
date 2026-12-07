# agente-energia

Agente de IA que analiza el consumo eléctrico de locales comerciales y explica, a gerentes sin formación técnica, dónde se está perdiendo dinero y qué hacer al respecto. Proyecto del hackathon **HACK[CIS] UNI 2026**, track *IA & Energía*. Licencia MIT.

## La idea

Un modelo de lenguaje **nunca calcula cifras**. Llama a herramientas deterministas y probadas (energía y demanda, hora punta, calidad de los datos, anomalías, energía reactiva, ahorro en soles, conciliación con la factura, lectura del plano unifilar en DXF) y redacta con lo que ellas devuelven. Un control en código, que no depende del prompt, y un revisor con contexto limpio vigilan lo que escribe:

1. **Verificador de cifras.** Cada cifra con unidad del informe debe rastrearse hasta un campo de una herramienta, con la misma unidad y el mismo valor al redondearlo como se escribió. Si el informe dice «al año», «al mes» o «en el evento» junto a una cifra, la fuente tiene que tener ese alcance: el total de un evento no pasa por anual (si el mismo valor figura en un campo con otro alcance, ese campo manda aunque la cifra aparezca también dentro de una frase). Todo hallazgo grave debe aparecer nombrado. Lo que no se puede respaldar se marca en rojo y el informe queda «con reparos» en lugar de aprobarse.
2. **Revisor independiente.** Otro prompt, con contexto limpio, puntúa el informe contra la evidencia. Su aprobación nunca pasa por encima del verificador.

En la interfaz, cada cifra del informe se subraya y enlaza con el paso de la herramienta que la respalda (panel de **Evidencia**).

> **Qué no garantiza.** Que una cifra exista en la evidencia no prueba que la frase diga algo correcto: el modelo puede atar una cifra real a la magnitud equivocada. Se vigilan el año, el mes y el evento; no todas las confusiones. Por eso las frases de ahorro las escribe el código y el modelo solo las copia.

**Pruébalo ahora, sin instalar nada ni tener GPU**, con datos sintéticos (reproduce respuestas grabadas del modelo mientras las herramientas y el verificador corren en vivo; ver [docs/DESPLIEGUE.md](docs/DESPLIEGUE.md)):

- <https://energia.racinghorse.net>: el local con mediciones (CSV) y su tarifa.
- <https://energia.racinghorse.net/recibos>: el **modo sin mediciones**, con solo recibos y plano. Para volver al anterior: <https://energia.racinghorse.net/csv>.

**Entrega del hackathon:** [video demo de 54 s](docs/Video_HACKCIS_2026.mp4) (con [subtítulos](docs/Video_HACKCIS_2026.srt) y [guion](docs/guion_del_video.md)) y [láminas en PDF](docs/Laminas_HACKCIS_2026.pdf). Todo con datos sintéticos.

## Qué se le puede preguntar

Con un modelo en marcha, cualquier cosa sobre el consumo del local, y la conversación continúa («¿y en junio?», «¿qué
tablero lo explica?»): comparar meses, detectar anomalías, proyectar el mes siguiente, identificar los medidores
principales y qué cuelga de cada uno según el unifilar, y qué hacer para ahorrar. Los datos viven en una base local,
no en el CSV. Tecnologías y despliegue: [docs/TECNOLOGIAS.md](docs/TECNOLOGIAS.md).

## Cómo sabemos que funciona

Locales sintéticos con anomalías inyectadas de verdad conocida que ningún sistema ve, tres sistemas puntuados con el mismo emparejador:

| Sistema | Corridas | Precisión | Recall | Hallazgos inventados | Cifras con respaldo |
|---|---|---|---|---|---|
| Línea base estadística (detectores sin modelo) | 6 | 100 % | 100 % | 0 | n/a |
| Modelo solo, sin herramientas | 6 | 54,5 % | 75,0 % | 15 | n/a |
| **Agente con herramientas** | 18 | **100 %** | 94,4 % | **0** | **100 %** |

(Línea base y agente son de la tanda 5; el modelo solo, de la tanda 4: corridas distintas sobre los mismos 6 locales. «Cifras con respaldo» se mide sobre el informe final, tras la ronda de corrección que permite el flujo.)

Lo que esto dice, sin adornos: **el agente no inventa**. En 36 corridas repartidas en tres tandas no dio un solo hallazgo falso, mientras que el modelo solo inventó 15 en 6. Lo que no dice: el agente comparte herramientas con la línea base, así que no «detecta más» que ella; añade la explicación y la verificación de cada cifra. Su recall depende además de que el modelo deje la lista final (en una de 18 corridas no la dejó). Son 6 locales: las diferencias de pocos puntos no son concluyentes. Tandas completas, protocolo y reservas en [docs/evaluacion](docs/evaluacion/README.md).

## Estado

`feature_list.json` declara cada funcionalidad y `scripts/verificar.py` dice cuáles tienen una prueba que pasa. Hoy hay **20 de 21 verificadas**: carga y limpieza, energía y hora punta, calidad, conciliación con la factura, inferencia de unidades y cadencia, esquemas de CSV de otros locales, anomalías, reactiva y ahorro, lectura de recibos, lectura del unifilar en DXF, el agente con verificador y revisor, la interfaz, el arnés de evaluación y la demostración grabada y el **modo sin mediciones** (solo recibos y plano). Pendiente: el unifilar genérico con respaldo de visión para planos en imagen o PDF (F15). Dos límites que conviene saber: con un CSV, la tarifa y las facturas se escriben en la configuración (los recibos alimentan solo el modo sin mediciones), y el plano se lee solo si es un DXF con cuadros de alimentadores.

## Uso

```powershell
python -m pip install -e ".[dev,recibos,unifilar]"  # Python 3.11; pandas se fija por debajo de la 3 (ver AGENTS.md, «Entorno»)
python scripts/verificar.py --calidad          # estado de las funcionalidades + estilo + cobertura
python -m agente_energia.web --demo            # interfaz con datos sintéticos y una tarifa de ejemplo
python -m agente_energia.evaluacion            # línea base, LLM solo y agente contra anomalías de verdad conocida
```

### Probarlo sin modelo ni GPU

```powershell
python -m agente_energia.web --demo --repetir demo/grabacion.json
```

El modo sin mediciones (solo recibos y plano sintéticos) tiene su propia grabación, con las cuatro preguntas sugeridas de ese modo:

```powershell
python -m agente_energia.web --demo-recibos --repetir demo/grabacion_recibos.json
```

(Para publicar la demostración detrás de un proxy con HTTPS: `--dominio-publico`, que solo se admite con `--demo` o `--demo-recibos`, junto a `--repetir` y una grabación hecha con datos sintéticos. La demostración pública corre así los dos modos en un mismo dominio; ver [docs/DESPLIEGUE.md](docs/DESPLIEGUE.md).)

`demo/grabacion.json` guarda lo que respondió **de verdad** Qwen3.5-9B a las tres preguntas sugeridas de la interfaz (se grabó con `--grabar`). Al reproducirlo, las herramientas y el verificador de cifras corren en vivo sobre los datos sintéticos: si una cifra grabada ya no tuviera respaldo, se marcaría igual. Una pregunta que no está grabada da un mensaje claro y no inventa una respuesta. Con `--retardo-demo 1.5` imita el ritmo de un modelo.

La interfaz abre en `http://127.0.0.1:8765`. Hace falta un servidor de modelo compatible con la API de OpenAI (con herramientas): por ejemplo `transformers serve Qwen/Qwen3.5-9B --port 8100 --reasoning off`, y luego

```powershell
$env:AGENTE_LLM_URL = "http://127.0.0.1:8100/v1"
$env:AGENTE_LLM_MODELO = "Qwen/Qwen3.5-9B"
# opcional: otro modelo para el revisor (más independiente)
$env:AGENTE_REVISOR_MODELO = "otro-modelo"
```

Con tus propios datos, primero se guardan en la base del local y la interfaz lee de ella:

```powershell
python -m pip install -e ".[bd]"
python -m agente_energia.base_local ingerir --bd local.duckdb --csv local.csv --config local.json --plano plano.dxf
python -m agente_energia.web --bd local.duckdb     # preguntas libres; --informe para el informe completo
```

También sin base: `python -m agente_energia.web --csv local.csv --config local.json`. El único insumo imprescindible es el CSV de mediciones; todo lo demás es opcional y, si falta, se apagan las herramientas que lo necesitan y el informe lo dice (sin tarifa no hay soles y las acciones salen ordenadas por gravedad). El JSON de configuración admite `jerarquia` (medidor padre → hijos), `tarifa`, `facturas_kwh` con `puntos_de_entrada`, `capacidad_kvar` del banco, `punto_facturacion`, `horario_cerrado`, `feriados`, `lectura` (separador, decimal, `dayfirst`, mapeo de columnas) y `unifilar` (ruta del plano).

**Plano unifilar:** `--unifilar plano.dxf` (o la clave `unifilar`). Un DWG se convierte antes (por ejemplo `dwg2dxf -y -o plano.dxf plano.dwg`, de LibreDWG; no se incluye en el repo por su licencia). El lector reconoce los **cuadros de alimentadores** (tablas con una columna por tablero) por sus etiquetas de fila, sin depender de dónde estén dibujados, y el inventario que el plano escribe (kVA, bancos de condensadores, relaciones de TC). Con eso cruza los nombres del plano con los puntos de medición y deriva la jerarquía de medidores y la potencia instalada de cada tablero; la herramienta `topologia_del_local` informa además el factor de demanda de cada uno (demanda máxima medida frente a la carga conectada del plano). Lo que el usuario escribe en la configuración manda sobre el plano. Límites: solo DXF; solo tablas con las etiquetas en la columna izquierda; las conexiones por cable entre tableros no se leen (si un tablero cuelga de otro por una transferencia, hay que decirlo en `jerarquia`); y las potencias de un plano son de diseño y orientativas. Para probarlo sin datos de nadie: `python scripts/generar_ejemplo_unifilar.py salidas/ejemplo` escribe un CSV y un plano sintéticos y dice cómo arrancar.

### Sin CSV: solo recibos (y el plano)

Si el local solo tiene recibos, el agente igual funciona, con otra fuente y lo dice:

```powershell
python -m agente_energia.web --demo-recibos                                   # 8 recibos y un plano sintéticos
python -m agente_energia.web --recibos recibos.json --unifilar plano.dxf      # recibos ya estructurados
python -m agente_energia.web --recibos carpeta_de_pdf --unifilar plano.dxf    # el modelo lee los PDF y el código los comprueba
```

Sin mediciones propias **no hay** picos por hora, consumo fuera de horario ni contador congelado: el consumo sale del recibo del proveedor y el informe lo declara. Lo que sí se puede decir con un recibo por mes: qué mes se disparó (más de 30 % sobre el mes anterior, el criterio de referencia del reto), si el precio de la energía saltó y cuánto se pagó de más, el exceso de reactiva que se repite (y si el plano ya muestra un banco que debería compensarlo), qué recibo no cuadra aritméticamente (un posible error de facturación para reclamar) y, con el plano, si lo facturado cabe en su carga. El ahorro se valora **con lo que cobraron los propios recibos**, en la moneda de cada uno y sin convertir entre soles y dólares. En recibos sintéticos con una anomalía de cada tipo (800 eventos en 200 corridas): precisión 100 %, recall 100 % y ninguna falsa alarma en 200 locales normales; `python scripts/evaluar_recibos.py` lo reproduce y [docs/evaluacion](docs/evaluacion/README.md) explica sus reservas (el generador y las reglas comparten criterio, y el ruido sintético es bajo).

## Privacidad

Los datos del local no salen de la máquina salvo hacia el servidor de modelo que se configure: si no es local, el arranque lo avisa. Los datos de terceros no viajan en el repositorio (el `.gitignore` los bloquea). Las ejecuciones guardan trazas solo si se pide una carpeta con `--trazas`; contienen lo que devolvieron las herramientas, así que deben quedar fuera del repo.

## Cómo se prueba

Pruebas primero, cobertura de al menos 80 %. Los errores llevan siempre `ERROR` (qué pasó), `WHY` (por qué importa) y `FIX` (qué hacer). Hubo revisiones independientes de calidad y de seguridad del agente, la interfaz y la demostración pública, además de `gitleaks`, `bandit` y `pip-audit`; sus hallazgos verificados se corrigieron con prueba salvo dos que quedan documentados, y todo está en [docs/SEGURIDAD.md](docs/SEGURIDAD.md). Los defectos que encontró la propia ejecución con el modelo real (una cifra anual que era del periodo, una acción que el modelo no veía por un recorte) quedaron cubiertos por pruebas.

Ver [AGENTS.md](AGENTS.md) para las convenciones, la estructura y lo que el agente garantiza y no garantiza.
