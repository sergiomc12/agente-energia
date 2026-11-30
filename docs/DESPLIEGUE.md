# Demostración pública sin GPU

La demostración de <https://energia.racinghorse.net> corre en una máquina virtual Linux **sin GPU**. No hay modelo de
lenguaje allí: se reproduce lo que Qwen3.5-9B respondió de verdad a las tres preguntas sugeridas
(`demo/grabacion.json`). Lo que corre en vivo en la máquina son las herramientas y el verificador de cifras, sobre los
datos sintéticos de la demo. Si una cifra grabada ya no tuviera respaldo en una herramienta, se marcaría igual que con el
modelo real.

Una pregunta que no está grabada da un mensaje claro y no inventa nada. Nunca se expone un análisis con datos reales:
`--dominio-publico` exige `--demo`, `--repetir` y una grabación marcada como hecha con datos sintéticos, y no admite
`--trazas` ni `--config`. La aplicación, además, solo acepta ese dominio junto con una grabación reproducida.

## Cómo se graba y cómo se reproduce

```powershell
# 1) Con un modelo real en marcha (AGENTE_LLM_URL / AGENTE_LLM_MODELO), una sola vez: guarda cada respuesta del modelo
python -m agente_energia.web --demo --grabar demo/grabacion.json

# 2) Sin modelo ni GPU, en cualquier máquina
python -m agente_energia.web --demo --repetir demo/grabacion.json --retardo-demo 1.5

# 3) Detrás de un proxy con HTTPS (la máquina virtual)
python -m agente_energia.web --demo --repetir demo/grabacion.json --retardo-demo 1.5 \
    --puerto 8095 --dominio-publico energia.racinghorse.net
```

Cada respuesta se guarda con una clave que no depende de lo que devolvieron las herramientas (un decimal distinto entre
Windows y Linux no la rompe) ni de la evidencia que se le muestra al revisor. Si se cambia una herramienta o un prompt,
las claves pueden dejar de coincidir: `tests/test_demo_grabacion.py` lo detecta (cada pregunta sugerida debe llegar hasta
un veredicto válido del revisor) y la solución es volver a grabar.

## La máquina virtual

- **Servicio** `energia.service` (systemd), usuario sin shell `energia`, código de solo lectura para el servicio:

```ini
[Service]
User=energia
Group=energia
WorkingDirectory=/opt/energia/app
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/opt/energia/venv/bin/python -m agente_energia.web --demo --repetir /opt/energia/app/demo/grabacion.json --retardo-demo 1.5 --puerto 8095 --dominio-publico energia.racinghorse.net
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
PrivateDevices=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
ProtectHostname=true
ProtectClock=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=true
RestrictRealtime=true
LockPersonality=true
SystemCallArchitectures=native
CapabilityBoundingSet=
MemoryMax=1G
TasksMax=128
```

- **nginx** (proxy inverso con HTTPS, certificado de Let's Encrypt con `certbot --webroot`). La aplicación ya envía su
  CSP estricta, `nosniff`, `no-referrer` y `no-store`; nginx añade HSTS, `X-Frame-Options` y `Permissions-Policy`, limita
  las peticiones por visitante y rechaza cuerpos de más de 16 KiB:

```nginx
limit_req_zone $binary_remote_addr zone=energia_web:10m rate=10r/s;
limit_req_zone $binary_remote_addr zone=energia_api:10m rate=20r/m;

server {
    listen 80;
    listen [::]:80;
    server_name energia.racinghorse.net;
    server_tokens off;
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 301 https://$host$request_uri; }
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name energia.racinghorse.net;
    server_tokens off;

    ssl_certificate     /etc/letsencrypt/live/energia.racinghorse.net/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/energia.racinghorse.net/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_prefer_server_ciphers off;
    ssl_session_cache shared:energia_ssl:5m;
    ssl_session_timeout 1h;
    ssl_session_tickets off;

    add_header Strict-Transport-Security "max-age=31536000" always;
    add_header X-Frame-Options "DENY" always;
    add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;

    client_max_body_size 16k;
    client_body_timeout 10s;
    client_header_timeout 10s;

    location = /api/analisis {          # preguntar es lo más caro: pocas por minuto y por visitante, solo POST
        limit_req zone=energia_api burst=5 nodelay;
        limit_except POST { deny all; }
        proxy_pass http://127.0.0.1:8095;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Connection "";
        proxy_read_timeout 60s;
    }

    location /archivos/ {              # el video y las láminas de la entrega: estáticos que sirve nginx
        alias /var/www/energia/;
        autoindex off;
        limit_req zone=energia_web burst=30 nodelay;
        add_header Strict-Transport-Security "max-age=31536000" always;   # los add_header se repiten:
        add_header X-Content-Type-Options "nosniff" always;               # un bloque que declara los suyos
        add_header X-Frame-Options "DENY" always;                         # descarta los del servidor
        add_header Referrer-Policy "no-referrer" always;
        add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;
    }

    location / {
        limit_req zone=energia_web burst=30 nodelay;
        proxy_pass http://127.0.0.1:8095;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Connection "";
        proxy_read_timeout 60s;
    }
}
```

## Qué se comprobó en producción

- HTTPS válido y `http` redirige a `https`.
- Las tres preguntas sugeridas dan en el servidor Linux **el mismo resultado** que con el modelo real: la primera
  «Verificado» con 22 cifras respaldadas, la segunda «Con reparos» (el revisor independiente da 0 en cifras trazables y
  explica por qué) y la tercera «Verificado» con 3 cifras.
- Un clic desde otra web llega a la página (200); la API sigue cerrada a otras webs (403).
- Reiniciar el servicio justo después de recibir tráfico arranca a la primera (`SO_REUSEADDR` en POSIX; sin él, los
  sockets en `TIME_WAIT` del proceso anterior bloquean el puerto hasta un minuto).

## Qué no hace esta demostración

No permite preguntas libres (no hay modelo), y su única pregunta «con reparos» es deliberada: muestra que el sistema no
da por buena una respuesta dudosa. Para preguntar lo que quieras, ejecuta el proyecto con un modelo propio (ver el
README).
