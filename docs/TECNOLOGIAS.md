# Tecnologías y herramientas de despliegue

## Cómo fluye la información

```
CSV de mediciones ─┐
Unifilar (DXF)    ─┼─► ingreso y limpieza ─► base DuckDB del local ─► herramientas deterministas (calculan)
Tarifa y ajustes  ─┘                                                            │
                                                                                ▼
Pregunta del usuario ─► agente (modelo de lenguaje: elige herramientas y redacta, no calcula)
                                                                                │
                                          verificador de cifras (código) ◄──────┤
                                          revisor independiente (si recomienda) ◄┘
                                                                                │
                                                                                ▼
                                              interfaz web: respuesta con cada cifra enlazada a su evidencia
```

El CSV es solo la puerta de entrada: se limpia una vez, se guarda en la base y el agente lee siempre de ella. Las
lecturas nuevas se agregan sin duplicar las que ya estaban.

## Tecnologías

| Parte | Con qué está hecha |
|---|---|
| Lenguaje | Python 3.11 |
| Cálculo | pandas 2.3 y numpy 2.2 (la versión 3 de pandas se evita: ver `AGENTS.md`, «Entorno») |
| Base de datos | DuckDB 1.5, un archivo por local |
| Esquemas y validación | pydantic 2 |
| Plano unifilar | ezdxf (lectura de DXF); un DWG se convierte antes con `dwg2dxf` de LibreDWG, que no se distribuye aquí |
| Recibos en PDF | pypdfium2 para el texto; el modelo lo estructura y el código comprueba la aritmética |
| Modelo de lenguaje | Qwen3.8-27B cuantizado (GGUF Q6), servido por `llama-server` de llama.cpp con la API compatible con OpenAI |
| Pronóstico | perfil por día de la semana o promedio del mes anterior, el que menos haya fallado en meses ya conocidos |
| Anomalías | reglas estadísticas sobre la base de cada medidor (no hay modelo entrenado) |
| Interfaz | servidor HTTP de la biblioteca estándar de Python; HTML, CSS y JavaScript sin librerías ni recursos externos |
| Pruebas y calidad | pytest, pytest-cov, ruff; gitleaks, bandit y pip-audit en las revisiones de seguridad |

No hay dependencia de un proveedor de modelo: sirve cualquier servidor compatible con la API de OpenAI que admita
herramientas (`AGENTE_LLM_URL`, `AGENTE_LLM_MODELO`).

## Despliegue

### Con modelo propio (preguntas libres)

Una estación de trabajo con Windows 11 y una GPU NVIDIA RTX PRO 5000 Blackwell (48 GB):

1. `llama-server` con el modelo, escuchando solo en `127.0.0.1`.
2. `python -m agente_energia.base_local ingerir --bd local.duckdb --csv lecturas.csv --config local.json --plano plano.dxf`
3. `python -m agente_energia.web --bd local.duckdb`, también en `127.0.0.1`.

Los datos del local y el modelo se quedan en la máquina. La aplicación no tiene usuarios ni contraseñas, así que no
se expone a la red: el equipo remoto la usa por escritorio remoto.

### Demostración pública (sin GPU)

Una máquina virtual Linux con servicios `systemd`, `nginx` como proxy inverso y certificado de Let's Encrypt
(`certbot`). Reproduce respuestas grabadas sobre datos sintéticos: **no admite preguntas libres** porque no hay modelo.
El detalle está en [DESPLIEGUE.md](DESPLIEGUE.md).

## Lo que haría falta para un cliente (propuesta, no construido)

- Autenticación y separación por cliente antes de exponer la interfaz en una red.
- Ingreso programado de lecturas desde el sistema de medición, en vez de archivos CSV.
- Un servidor con GPU en la red del cliente, o un modelo contratado si el cliente acepta que sus datos salgan.
