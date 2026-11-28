# agente-energia

Agente de IA que analiza el consumo eléctrico de locales comerciales y explica, a gerentes sin formación técnica, dónde se está perdiendo dinero y qué hacer al respecto. Proyecto del hackathon **HACK[CIS] UNI 2026**, track *IA & Energía*. Licencia MIT.

## Idea central

Un modelo de lenguaje **nunca calcula cifras**: llama a herramientas deterministas y probadas (energía, demanda, hora punta, reactiva, calidad de datos, lectura de recibos y del unifilar), y cada número que muestra se puede rastrear hasta su evidencia. Si los datos no alcanzan, el agente lo dice en lugar de adivinar.

## Estado

El proyecto está en construcción. `feature_list.json` declara cada funcionalidad y `scripts/verificar.py` dice cuáles tienen una prueba que pasa. Hoy están las herramientas de datos (carga, energía y demanda, calidad) y el generador de datos sintéticos. El agente y la interfaz están pendientes.

## Uso

```powershell
python -m pip install -e ".[dev]"
python scripts/verificar.py --calidad     # estado de las funcionalidades + estilo + cobertura >= 80 %
python -m pytest                          # solo las pruebas
```

Los datos reales del cliente **no viajan en el repositorio**. Se leen desde una carpeta local indicada en la variable de entorno `AGENTE_DATOS_DIR`. Para probar sin ellos hay un generador sintético (`agente_energia.sintetico.generador`) con la misma forma y los mismos defectos que el CSV real.

Ver [AGENTS.md](AGENTS.md) para las convenciones del proyecto.
