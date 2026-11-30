# agente-energia

Agente de IA que analiza el consumo eléctrico de locales comerciales y explica, a gerentes sin formación técnica, dónde se está perdiendo dinero y qué hacer al respecto. Proyecto del hackathon **HACK[CIS] UNI 2026**, track *IA & Energía*. Licencia MIT.

## La idea

Un modelo de lenguaje **nunca calcula cifras**. Llama a herramientas deterministas y probadas (energía y demanda, hora punta, calidad de los datos, anomalías, energía reactiva, ahorro en soles, conciliación con la factura, lectura de recibos) y redacta con lo que ellas devuelven. Dos controles en código, que no dependen del prompt, vigilan lo que escribe:

1. **Verificador de cifras.** Cada cifra con unidad del informe debe rastrearse hasta un campo de una herramienta, con la misma unidad y el mismo valor al redondearlo como se escribió. Si el informe dice «al año» junto a una cifra, la fuente tiene que ser anual: un monto del periodo no pasa por anual. Todo hallazgo grave debe aparecer nombrado. Lo que no se puede respaldar se marca en rojo y el informe queda «con reparos» en lugar de aprobarse.
2. **Revisor independiente.** Otro prompt, con contexto limpio, puntúa el informe contra la evidencia. Su aprobación nunca pasa por encima del verificador.

En la interfaz, cada cifra del informe se subraya y enlaza con el paso de la herramienta que la respalda (panel de **Evidencia**).

> **Qué no garantiza.** Que una cifra exista en la evidencia no prueba que la frase diga algo correcto: el modelo puede atar una cifra real a la magnitud equivocada. Se vigilan el año, el mes y el evento; no todas las confusiones. Por eso las frases de ahorro las escribe el código y el modelo solo las copia.

**Pruébalo ahora, sin instalar nada ni tener GPU:** <https://energia.racinghorse.net> (demostración con datos sintéticos; reproduce respuestas grabadas del modelo mientras las herramientas y el verificador corren en vivo; ver [docs/DESPLIEGUE.md](docs/DESPLIEGUE.md)).

**Entrega del hackathon:** [video demo de 54 s](docs/Video_HACKCIS_2026.mp4) (con [subtítulos](docs/Video_HACKCIS_2026.srt) y [guion](docs/guion_del_video.md)) y [láminas en PDF](docs/Laminas_HACKCIS_2026.pdf). Todo con datos sintéticos.

## Cómo sabemos que funciona

Locales sintéticos con anomalías inyectadas de verdad conocida que ningún sistema ve, tres sistemas puntuados con el mismo emparejador:

| Sistema | Corridas | Precisión | Recall | Hallazgos inventados | Cifras con respaldo |
|---|---|---|---|---|---|
| Línea base estadística (detectores sin modelo) | 6 | 100 % | 100 % | 0 | n/a |
| Modelo solo, sin herramientas | 6 | 54,5 % | 75,0 % | 15 | n/a |
| **Agente con herramientas** | 18 | **100 %** | 94,4 % | **0** | **100 %** |

Lo que esto dice, sin adornos: **el agente no inventa**. En 36 corridas repartidas en tres tandas no dio un solo hallazgo falso, mientras que el modelo solo inventó 15 en 6. Lo que no dice: el agente comparte herramientas con la línea base, así que no «detecta más» que ella; añade la explicación y la verificación de cada cifra. Su recall depende además de que el modelo deje la lista final (en una de 18 corridas no la dejó). Son 6 locales: las diferencias de pocos puntos no son concluyentes. Tandas completas, protocolo y reservas en [docs/evaluacion](docs/evaluacion/README.md).

## Estado

`feature_list.json` declara cada funcionalidad y `scripts/verificar.py` dice cuáles tienen una prueba que pasa. Hoy hay **14 de 16 verificadas**: carga y limpieza, energía y hora punta, calidad, conciliación con la factura, inferencia de unidades y cadencia, esquemas de CSV de otros locales, anomalías, reactiva y ahorro, lectura de recibos, el agente con verificador y revisor, la interfaz y el arnés de evaluación. Pendiente: lectura del unifilar (F09, F15). Cobertura de pruebas: 99 %.

## Uso

```powershell
python -m pip install -e ".[dev,recibos]"      # Python 3.11; pandas se fija por debajo de la 3 (ver AGENTS.md, «Entorno»)
python scripts/verificar.py --calidad          # estado de las funcionalidades + estilo + cobertura
python -m agente_energia.web --demo            # interfaz con datos sintéticos y una tarifa de ejemplo
python -m agente_energia.evaluacion            # línea base, LLM solo y agente contra anomalías de verdad conocida
```

### Probarlo sin modelo ni GPU

```powershell
python -m agente_energia.web --demo --repetir demo/grabacion.json
```

(Para publicar la demostración detrás de un proxy con HTTPS: `--dominio-publico`, que solo se admite con `--demo --repetir` y una grabación hecha con datos sintéticos; ver [docs/DESPLIEGUE.md](docs/DESPLIEGUE.md).)

`demo/grabacion.json` guarda lo que respondió **de verdad** Qwen3.5-9B a las tres preguntas sugeridas de la interfaz (se grabó con `--grabar`). Al reproducirlo, las herramientas y el verificador de cifras corren en vivo sobre los datos sintéticos: si una cifra grabada ya no tuviera respaldo, se marcaría igual. Una pregunta que no está grabada da un mensaje claro y no inventa una respuesta. Con `--retardo-demo 1.5` imita el ritmo de un modelo.

La interfaz abre en `http://127.0.0.1:8765`. Hace falta un servidor de modelo compatible con la API de OpenAI (con herramientas): por ejemplo `transformers serve Qwen/Qwen3.5-9B --port 8100 --reasoning off`, y luego

```powershell
$env:AGENTE_LLM_URL = "http://127.0.0.1:8100/v1"
$env:AGENTE_LLM_MODELO = "Qwen/Qwen3.5-9B"
# opcional: otro modelo para el revisor (más independiente)
$env:AGENTE_REVISOR_MODELO = "otro-modelo"
```

Con tus propios datos: `python -m agente_energia.web --csv local.csv --config local.json`. El JSON de configuración admite `jerarquia` (medidor padre → hijos), `tarifa`, `facturas_kwh` con `puntos_de_entrada`, `capacidad_kvar` del banco, `punto_facturacion`, `horario_cerrado`, `feriados` y `lectura` (separador, decimal, `dayfirst`, mapeo de columnas).

## Privacidad

Los datos del local no salen de la máquina salvo hacia el servidor de modelo que se configure: si no es local, el arranque lo avisa. Los datos de terceros no viajan en el repositorio (el `.gitignore` los bloquea). Las ejecuciones guardan trazas solo si se pide una carpeta con `--trazas`; contienen lo que devolvieron las herramientas, así que deben quedar fuera del repo.

## Cómo se prueba

Pruebas primero, cobertura de al menos 80 % (hoy 99 %). Los errores llevan siempre `ERROR` (qué pasó), `WHY` (por qué importa) y `FIX` (qué hacer). Hubo revisiones independientes de calidad y de seguridad del agente, la interfaz y la demostración pública, además de `gitleaks`, `bandit` y `pip-audit`; sus hallazgos verificados se corrigieron con prueba y todo está en [docs/SEGURIDAD.md](docs/SEGURIDAD.md), incluido lo que no se corrigió. Los defectos que encontró la propia ejecución con el modelo real (una cifra anual que era del periodo, una acción que el modelo no veía por un recorte) quedaron cubiertos por pruebas.

Ver [AGENTS.md](AGENTS.md) para las convenciones, la estructura y lo que el agente garantiza y no garantiza.
