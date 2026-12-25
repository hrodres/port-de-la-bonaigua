# Port de la Bonaigua (C-28) — Sort ⇄ Vielha

![Estado del Port de la Bonaigua en móvil](docs/screenshot-mobile.jpg)

Web en vivo: <https://bonaigua.hlab533.com/>  
Este repo es la fuente del código; la web se sirve ejecutando `serve.py` (Docker en `docker-apps`).

Una sola pantalla, sin scroll, para saber si se puede pasar ahora por el Port de la Bonaigua y cuál es el próximo cierre o apertura previsto, sea cual sea el motivo. Los textos son agnósticos: no están atados a una incidencia, unas obras ni unas fechas concretas; el detalle viene de las fuentes en vivo.

## Qué muestra

- Cartelón grande: **OBERT**, **TALLAT**, **AMB RESTRICCIONS**, **PAS ALTERNATIU** o **SENSE DADES**.
- «Ara»: si hay corte activo o se puede circular.
- «Pròxima previsió»: el siguiente cierre/apertura previsto por cualquier motivo — incidencia futura o activa del SCT, u horario programado. Si el SCT no publica hora, se indica expresamente en vez de inventarla.
- Fuente visible en el propio cartelón: Servei Català de Trànsit (SCT), número de aviso y hora de consulta.
- Meteo de la estación Meteocat XEMA Z1 «Bonaigua (2.262 m)»: temperatura, nieve, viento y lluvia.
- Botones: mapa del SCT, teléfono 012 e **ℹ Info** con la explicación de lectura y las fuentes.

## Fuentes

- **Estado e incidencias:** JSON público del Servei Català de Trànsit  
  `https://cit.transit.gencat.cat/citwebjson/cit_incidents.json`  
  Filtro: carretera `C-28` o municipios de Aran (`*ARAN*`). Caché de 120 s en el servidor.
- **Meteo:** Meteocat (XEMA), estación Z1 «Bonaigua (2.262 m)». Es una medición en la estación, no una previsión del tramo.
- **Cámara:** foto de la webcam de Baqueira Beret «Bonaigua 2070» en la ruta `/camara.jpg` del servidor en vivo.
- **Govern/Territori:** RSS de notas de prensa, solo expuesto en `/status.json`.

## Requisitos

- Python **≥ 3.11** (usa `zoneinfo`). Solo biblioteca estándar.
- Pillow **opcional**: solo comprime la foto de cámara; sin Pillow se reenvía tal cual.
- Salida a internet hacia SCT, Meteocat, Govern, Baqueira y Open-Meteo (referencia de viento).

## Despliegue del servidor en vivo

```bash
git clone https://github.com/hrodres/port-de-la-bonaigua.git
cd port-de-la-bonaigua

# Prueba rápida
PORT=8100 BIND=0.0.0.0 python3 serve.py
```

Con systemd (la unit incluida asume `/opt/bonaigua-web`):

```bash
sudo mkdir -p /opt/bonaigua-web
sudo cp serve.py bonaigua-web.service /opt/bonaigua-web/
# Edita WorkingDirectory/ExecStart/ReadWritePaths si usas otra ruta.
sudo cp /opt/bonaigua-web/bonaigua-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bonaigua-web
curl -s http://127.0.0.1:8100/healthz
```

> Sin autenticación: pensado para LAN/WireGuard o detrás de un proxy con auth/TLS. No exponer a internet sin esa protección.

## Rutas del servidor

| Ruta | Contenido |
|---|---|
| `/` | Página de una pantalla; se autoactualiza cada 2 minutos con cuenta atrás visible. |
| `/status.json` | Estado calculado, incidencias, meteo y metadatos para máquina. |
| `/healthz` | `{ok, stale, age_s, error}`. |
| `/camara.jpg` | Foto actual de la webcam. |
| `/assets/<nom>.jpg` | Imágenes estáticas opcionales. |

## Variables de entorno

| Variable | Defecto | Uso |
|---|---|---|
| `PORT` | `8100` | Puerto HTTP del servidor. |
| `BIND` | `0.0.0.0` | Interfaz de escucha. |
| `BONAIGUA_TZ` | `Europe/Madrid` | Zona horaria. |
| `BONAIGUA_TTL` | `120` | Caché del SCT en segundos. |
| `BONAIGUA_UPSTREAM` | JSON del SCT | URL de incidencias. |
| `BONAIGUA_GOV_RSS` | RSS de Govern | Notas de prensa. |
| `BONAIGUA_METEOCAT_URL` | Ficha XEMA Z1 | Meteo oficial. |

## Comportamiento ante fallos

Verificado con las fuentes caídas:

- SCT caído y caché fría: `/` responde **200** con «SENSE DADES» y aviso de falta de conexión; no hace 500.
- SCT caído y caché caliente: sirve el último dato bueno marcado como desactualizado («dades en memòria»).
- Incidencia futura publicada: muestra OBERT ahora y «Tancament previst: …» como previsión.
- Una incidencia activa (nieve, accidente…) siempre prevalece sobre cualquier aviso u horario programado.

El horario programado de obras vive en las constantes `OBRES_*` de `serve.py`; si cambian las obras, se ajustan ahí. El resto — SCT en vivo y previsión genérica de cierre/apertura — no depende de fechas concretas.

## Licencia

MIT. Ver `LICENSE`.
