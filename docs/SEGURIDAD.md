# Seguridad

Qué se revisó, con qué, qué se encontró y qué quedó sin corregir. Lo que no se corrigió está al final y es parte del
documento a propósito.

## Qué hay que proteger

| Superficie | Riesgo principal | Defensa |
|---|---|---|
| Interfaz local (`--csv`) | Que otra página del navegador lea los datos de un local (DNS rebinding, CSRF) | Escucha solo en `127.0.0.1`; `Host` y `Origin` deben ser locales; cabeceras de seguridad en toda respuesta |
| Demostración pública (`--dominio-publico`) | Abuso de la demo, exposición de datos reales por error | Solo `--demo --repetir` con una grabación marcada como sintética; sin modelo (no gasta GPU); límites en nginx; usuario sin shell y `systemd` endurecido |
| Modelo de lenguaje | Que se inventen cifras o se obedezca texto hostil de los datos | Verificador de cifras en código; revisor con delimitador aleatorio; las herramientas no reciben rutas ni URLs |
| Repositorio | Secretos o datos de terceros publicados | `gitleaks`, revisión del historial, `.gitignore` que bloquea `.env`, datos y grabaciones privadas |

## Herramientas de código abierto ejecutadas

| Herramienta | Qué revisa | Resultado |
|---|---|---|
| [gitleaks](https://github.com/gitleaks/gitleaks) 8.30 | secretos en **todo el historial** de git | 0 hallazgos |
| [bandit](https://github.com/PyCQA/bandit) | análisis estático de seguridad del código de `src/` (unas 11 mil líneas) | 0 hallazgos |
| [pip-audit](https://github.com/pypa/pip-audit) | vulnerabilidades conocidas en las dependencias instaladas | 0 vulnerabilidades |

```powershell
gitleaks git . --redact --no-banner
uvx bandit -r src -q
uv pip freeze | grep -v "^-e" > requisitos.txt ; uvx --from pip-audit pip-audit -r requisitos.txt --no-deps --disable-pip
```

Estas herramientas no sustituyen a las revisiones de abajo: no entienden, por ejemplo, que un `Host` repetido o un
`Sec-Fetch-Site` mal tratado son un problema.

## Revisiones independientes

Tres agentes distintos revisaron el código sin editarlo (solo lectura) y reprodujeron lo que afirmaban ejecutándolo.

**Antes de publicar el repositorio.** El historial se revisó buscando secretos, datos personales, rutas locales, IPs y
nombres o cifras de terceros, y se reescribió para eliminar lo que sobraba. Verificación posterior: 0 coincidencias en el
contenido, los mensajes y los nombres de archivo de todos los commits, y una sola identidad de autoría neutral.

**Seguridad del código nuevo** (casete, dominio público, `HEAD`): sin hallazgos críticos ni altos. Estado de los 10:

| Hallazgo | Estado |
|---|---|
| M1 · un visitante puede ocupar el único cupo de análisis y dejar a los demás con 429 | Corregido: la demo pública atiende hasta 4 análisis a la vez; además, 20 preguntas por minuto y visitante en nginx |
| M2 · `--dominio-publico` no exigía `--demo`, así que se podían exponer datos reales | Corregido: exige `--demo`, `--repetir` y grabación marcada como sintética, y rechaza `--trazas` y `--config`; la aplicación solo lo admite con una grabación reproducida |
| B1 · una grabación hostil (anidamiento enorme, `Infinity`, archivo gigante) daba un traceback | Corregido: error accionable y tope de 8 MiB |
| B2 · `--retardo-demo nan` o `inf` | Corregido: solo de 0 a 30 segundos |
| B3 · un `Origin` o una dirección mal formados cortaban la conexión sin respuesta | Corregido: 403 y 400 |
| B4 · `Host` repetido, puerto vacío, `Origin` con ruta | Corregido (no se exige todavía que el host del `Origin` coincida con el del `Host`) |
| B5 · la aplicación no deja rastro de los 403 y 429 | **No corregido**: nginx registra las peticiones; la aplicación no |
| B6 · reiniciar tras recibir tráfico puede fallar con `EADDRINUSE` en Linux | Corregido y **observado en producción** antes de corregirlo; ahora `SO_REUSEADDR` en POSIX |
| B7 · una grabación con datos reales podría subirse con `git add .` | Corregido en parte: `.gitignore` cubre `grabaciones/` y `*.casete.json`; el archivo temporal sigue teniendo nombre predecible |
| B8 · cada consulta de un trabajo copia en profundidad el resultado | **No corregido**: son decenas de KB bajo límite de peticiones |

**Calidad del código nuevo.** Encontró dos fallos altos, ambos corregidos:

- **Un clic desde otra web daba 403.** Una navegación desde un enlace de otro sitio lleva `Sec-Fetch-Site: cross-site` y
  ningún `Origin`; el servidor la rechazaba. La demo pública era inaccesible desde cualquier enlace (por ejemplo, el de
  un formulario), aunque la URL escrita a mano y `HEAD` sí funcionaban. Se comprobó en producción antes de corregirlo.
  Ahora esa navegación llega solo a las tres páginas estáticas; la API sigue cerrada a otras webs.
- **La guarda de `--dominio-publico` no impedía exponer datos reales** (mismo hallazgo que M2).

También corrigió, con pruebas: la clave del revisor dependía de la evidencia calculada en vivo, de modo que cualquier
cambio futuro en una herramienta lo dejaba mudo sin avisar; un fallo de escritura envenenaba la sesión de grabación; un
archivo vacío o con BOM daba un error engañoso; el `Origin` IPv6 no comprobaba el puerto; y varias pruebas no
probaban lo que decían (se rehicieron o se quitaron).

## Lo que no se corrigió o no se garantiza

- **La demostración pública no tiene trazabilidad de seguridad propia** (B5): para ver abusos hay que mirar los
  registros de nginx.
- **Dos procesos sobre el mismo archivo de grabación se pisarían**: hay un solo grabador a la vez, y está documentado.
- **El modelo local es intermitente.** El verificador de cifras no prueba que una frase diga algo correcto, solo que cada
  cifra con unidad existe en una herramienta con la misma magnitud y alcance temporal.
- **Los resultados de evaluación son de 6 locales sintéticos.** Ver [evaluacion/README.md](evaluacion/README.md).
- **El `Host` y el `Origin` no son una defensa contra abuso por `curl`**: cualquier cliente que no sea un navegador puede
  mandar los que quiera. Protegen a quien usa un navegador. El abuso lo frenan nginx (límites) y que la demostración no
  tenga nada que robar ni gaste GPU.
