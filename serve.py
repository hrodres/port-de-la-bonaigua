#!/usr/bin/env python3
"""
bonaigua-web — estat del Port de la Bonaigua (C-28).

Mostra les fonts oficials separades, cadascuna amb la seva hora; no les
fusiona en un únic semàfor quan es contradiuen:

  1. SCT (Servei Català de Trànsit) en directe — JSON públic d'incidències.
  2. Govern / Territori — RSS de notes de premsa del departament 45 +
     l'anunci verificat de l'aturada d'obres per Nadal (19/12/2026).
  3. Meteocat (XEMA) — estació Z1 «Bonaigua (2.262 m)» al coll, resum diari.

Rutes:
  /              pàgina HTML (es refresca sola)
  /status.json   estat per font + meteo oficial + horari calculat
  /healthz       {ok, stale, age_s, error}
  /camara.jpg    webcam Baqueira Beret «Bonaigua 2070» (Cap del Port)
  /assets/<nom>  imatges estàtiques
"""
import html
import io
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, time as dtime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

UPSTREAM = os.environ.get("BONAIGUA_UPSTREAM", "https://cit.transit.gencat.cat/citwebjson/cit_incidents.json")
GOV_RSS = os.environ.get(
    "BONAIGUA_GOV_RSS",
    "https://govern.cat/salapremsa/api/v1/rss/search?objectType=1&departament=45")
GOV_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
    "Accept-Language": "ca-ES,es;q=0.8",
    "Referer": "https://govern.cat/salapremsa/notes-premsa",
}
METEOCAT_URL = os.environ.get(
    "BONAIGUA_METEOCAT_URL",
    "https://www.meteo.cat/observacions/xema/dades?codi=Z1")
# Open-Meteo només com a referència de velocitat del vent a la mateixa coordenada
# (la font oficial mostrada és Meteocat XEMA Z1; la API de Meteocat exigeix clau).
WEATHER_URL = (
    "https://api.open-meteo.com/v1/forecast?latitude=42.647&longitude=0.985"
    "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,wind_gusts_10m,precipitation,snowfall"
    "&timezone=Europe%2FMadrid"
)
PORT = int(os.environ.get("PORT", "8100"))
BIND = os.environ.get("BIND", "0.0.0.0")
TZ = ZoneInfo(os.environ.get("BONAIGUA_TZ", "Europe/Madrid"))
CACHE_TTL = int(os.environ.get("BONAIGUA_TTL", "120"))
WEATHER_TTL = 600
GOV_TTL = 900
METEOCAT_TTL = 600
TIMEOUT = 15
UA = "Mozilla/5.0 (bonaigua-web; OpenClaw)"
HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "assets")
CACHE_FILE = os.environ.get("BONAIGUA_CACHE_FILE", os.path.join(HERE, "last_good.json"))

# Webcams oficials de Baqueira Beret al sector de Bonaigua (S3, actualització ~15 min).
# El SCT no publica cap càmera viària sobre la C-28 a la Bonaigua.
CAMERAS = {
    "2070": ("Bonaigua 2070",
             "https://baqueira-static.s3.eu-south-2.amazonaws.com/webcams/miniaturas/1-Bonaigua-bonaigua_2000_pos1-large.jpg"),
    "capdelport": ("TS Cap del Port",
                   "https://baqueira-static.s3.eu-south-2.amazonaws.com/webcams/miniaturas/3-Bonaigua-bonaigua_2000_pos5-large.jpg"),
    "2000": ("Bonaigua 2000",
             "https://baqueira-static.s3.eu-south-2.amazonaws.com/webcams/miniaturas/4-Bonaigua-bonaigua_2000_pos9-large.jpg"),
}
CAM_TTL = 300
IMG_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36"

# Obres d'estabilització de talussos: horari acordat el 28/11/2026 i aturada de Nadal.
OBRES_NADAL_INICI = datetime(2026, 12, 20, 0, 0, tzinfo=TZ)
OBRES_FI = datetime(2027, 1, 11, 0, 0, tzinfo=TZ)
OBRES_TALLS = [(dtime(8, 30), dtime(14, 30)), (dtime(15, 30), dtime(17, 30))]
# Anunci de Territori/Govern verificat el 19/12/2026 (premsa que el cita: 3Cat/Segre).
# El RSS del Govern no permet cercar per text; es mostra amb la seva data pròpia.
TERRITORI_ANUNCI = {
    "data": "19/12/2026",
    "titol": "Territori va aixecar els talls programats per Nadal",
    "detall": (
        "Segons l'anunci del Departament de Territori recollit per la premsa el 19/12, "
        "del 20 de desembre al 10 de gener s'aturen els talls programats per obres; "
        "la circulació per la Bonaigua havia de quedar sense restriccions horàries, "
        "amb represa de les obres l'11 de gener de 2027."),
    "font_url": "https://www.3cat.cat/3catinfo/saixequen-les-restriccions-per-les-obres-al-port-de-la-bonaigua-fins-al-gener/noticia/3446198/",
}

MESOS = ["gener", "febrer", "març", "abril", "maig", "juny", "juliol", "agost",
         "setembre", "octubre", "novembre", "desembre"]
DIES = ["dilluns", "dimarts", "dimecres", "dijous", "divendres", "dissabte", "diumenge"]

WMO = {
    0: ("☀️", "Cel serè"), 1: ("🌤️", "Pràcticament serè"), 2: ("⛅", "Parcialment núvol"),
    3: ("☁️", "Núvol"), 45: ("🌫️", "Boira"), 48: ("🌫️", "Boira glaçada"),
    51: ("🌦️", "Plugim feble"), 53: ("🌦️", "Plugim"), 55: ("🌦️", "Plugim fort"),
    56: ("🌧️", "Plugim gelat"), 57: ("🌧️", "Plugim gelat fort"),
    61: ("🌧️", "Pluja feble"), 63: ("🌧️", "Pluja"), 65: ("🌧️", "Pluja forta"),
    66: ("🌧️", "Pluja gelada"), 67: ("🌧️", "Pluja gelada forta"),
    71: ("🌨️", "Neu feble"), 73: ("🌨️", "Neu"), 75: ("❄️", "Neu forta"), 77: ("❄️", "Neu granulada"),
    80: ("🌦️", "Xàfecs febles"), 81: ("🌧️", "Xàfecs"), 82: ("⛈️", "Xàfecs forts"),
    85: ("🌨️", "Xàfecs de neu"), 86: ("❄️", "Xàfecs de neu forts"),
    95: ("⛈️", "Tempesta"), 96: ("⛈️", "Tempesta amb pedra"), 99: ("⛈️", "Tempesta forta amb pedra"),
}

_lock = threading.Lock()
_state = {"ts": 0.0, "data": None, "error": None}
_wlock = threading.Lock()
_weather = {"ts": 0.0, "data": None}
_glock = threading.Lock()
_gov = {"ts": 0.0, "data": None, "error": None}
_mlock = threading.Lock()
_meteocat = {"ts": 0.0, "data": None, "error": None}
_camlock = threading.Lock()
_camcache = {}


def _now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def _fetch_once(url, headers=None):
    h = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        chunks = []
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
        data = b"".join(chunks)
        expected = r.headers.get("Content-Length")
        if expected is not None:
            try:
                if len(data) != int(expected):
                    raise IOError("truncated body: %d/%s bytes" % (len(data), expected))
            except ValueError:
                pass
        return data


def _fetch(url, headers=None, raw=False, attempts=3):
    last_exc = None
    for attempt in range(attempts):
        try:
            data = _fetch_once(url, headers=headers)
            text = data.decode("utf-8", "replace")
            return text if raw else json.loads(text)
        except Exception as e:  # noqa: BLE001
            last_exc = e
            if attempt + 1 >= attempts:
                raise
            time.sleep(0.6 * (attempt + 1))
    raise last_exc


# ---------------------------------------------------------------- dades SCT

def _parse(raw):
    incidents = raw.get("incidents") or []
    relevant = []
    for i in incidents:
        road = (i.get("descCarretera") or "").upper().replace(" ", "")
        muni = (i.get("nomMunicipi") or "").upper()
        if road == "C-28" or "ARAN" in muni:
            relevant.append(i)
    # El SCT marca el tall amb «Calçada tallada» a descripcioNivell (nivell 4 o 5).
    cut = [i for i in relevant if "tallada" in (i.get("descripcioNivell") or "").lower()]
    if cut:
        status = "cut"
    elif relevant:
        status = "restringit"
    else:
        status = "obert"

    def fmt(i):
        return {
            "carretera": i.get("descCarretera"),
            "municipi": i.get("nomMunicipi"),
            "km": "%s–%s" % (i.get("quilometreInicial"), i.get("quilometreFinal"))
            if i.get("quilometreInicial") is not None else None,
            "nivell": i.get("nivell"),
            "estat": i.get("descripcioNivell"),
            "causa": i.get("descripcioCausa"),
            "sentit": i.get("descripcioSentits"),
            "desde": i.get("dataHora"),
            "info": i.get("infoAdicional"),
            "identificador": i.get("identificador"),
            "versio": i.get("versio"),
            "tipus_codi": i.get("codiTipusAfectacio"),
            "origen": i.get("nomOrigen") or i.get("codiOrigen"),
            "fi": (i.get("dataHoraFi") or i.get("dataFi")
                   or i.get("dataHoraFinalitzacio") or i.get("dataPrevistaFi")),
        }

    return {
        "status": status,
        "incidencies": [fmt(i) for i in relevant],
        "total_incidencies_sct": len(incidents),
        "data_peticio_sct": raw.get("dataPeticio"),
    }


def current(force=False):
    now = time.time()
    with _lock:
        if not force and _state["data"] is not None and now - _state["ts"] < CACHE_TTL:
            return _state
        try:
            parsed = _parse(_fetch(UPSTREAM))
            parsed["actualitzat"] = _now_iso()
            parsed["stale"] = False
            parsed["error"] = None
            _state.update(ts=time.time(), data=parsed, error=None)
            try:
                tmp = CACHE_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(parsed, f, ensure_ascii=False)
                os.replace(tmp, CACHE_FILE)
            except OSError:
                pass
        except Exception as e:  # noqa: BLE001
            err = "%s: %s" % (type(e).__name__, e)
            if _state["data"] is None:
                try:
                    with open(CACHE_FILE, encoding="utf-8") as f:
                        old = json.load(f)
                    old["stale"] = True
                    old["error"] = err
                    _state.update(ts=time.time(), data=old, error=err)
                except Exception:
                    _state.update(ts=time.time(), data={
                        "status": "desconegut", "incidencies": [], "stale": True,
                        "error": err, "actualitzat": None}, error=err)
            else:
                d = dict(_state["data"])
                d["stale"] = True
                d["error"] = err
                _state.update(ts=time.time(), data=d, error=err)
        return _state


# ---------------------------------------------------------------- Govern / Territori (RSS)

def _gov_parse(xml_text):
    root = ET.fromstring(xml_text)
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub = (it.findtext("pubDate") or "").strip()
        if title and link:
            items.append({"titol": title, "enllac": link, "pubDate": pub})
    items = items[:5]
    latest = None
    if items:
        try:
            dt = parsedate_to_datetime(items[0]["pubDate"])
            if dt is not None and dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            latest = dt.astimezone(TZ).isoformat(timespec="seconds") if dt else None
        except Exception:
            latest = None
    return {
        "font": "Govern de Catalunya — Territori, Habitatge i Transició Ecològica (notes de premsa)",
        "url": GOV_RSS,
        "items": items,
        "darrera_data": latest,
        "obtingut": _now_iso(),
        # L'anunci concret de Nadal no surt al RSS (sense cerca per text): dada verificada 19/12.
        "anunci_nadal": dict(TERRITORI_ANUNCI),
    }


def gov_notes(force=False):
    now = time.time()
    with _glock:
        if not force and _gov["data"] is not None and now - _gov["ts"] < GOV_TTL:
            return _gov["data"]
    try:
        xml_text = _fetch(GOV_RSS, headers=GOV_HEADERS, raw=True)
        data = _gov_parse(xml_text)
        with _glock:
            _gov.update(ts=time.time(), data=data, error=None)
        return data
    except Exception as e:  # noqa: BLE001
        with _glock:
            _gov["error"] = "%s: %s" % (type(e).__name__, e)
            data = _gov["data"]
        if data is not None:
            return data
        return {
            "font": "Govern de Catalunya — Territori (notes de premsa)",
            "url": GOV_RSS,
            "items": [],
            "darrera_data": None,
            "obtingut": None,
            "anunci_nadal": dict(TERRITORI_ANUNCI),
            "error": "%s: %s" % (type(e).__name__, e),
        }


# ---------------------------------------------------------------- Meteocat XEMA Z1

def _num(txt, pattern):
    m = re.search(pattern, txt)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def _meteocat_parse(page_html):
    # Text net de la fitxa pública XEMA Z1 (sense clau d'API).
    # La pàgina Meteocat trae un carácter roto («estï¿½») en la nota de TU:
    # se descarta la nota entera y solo se conserva el «Resum diari».
    txt = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page_html, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", html.unescape(txt))
    txt = txt.replace("estï¿½", "està")
    i = txt.find("Resum diari")
    seg = txt[i:i + 1600] if i >= 0 else ""
    out = {
        "font": "Meteocat (XEMA) — estació Z1 «Bonaigua (2.262 m)», Port de la Bonaigua",
        "url": METEOCAT_URL,
        "obtingut": _now_iso(),
        "resum": seg.strip(),
        "temp_mitjana": _num(seg, r"Temperatura mitjana\s+(-?[\d\.,]+)"),
        "temp_maxima": _num(seg, r"Temperatura màxima\s+(-?[\d\.,]+)"),
        "temp_minima": _num(seg, r"Temperatura mínima\s+(-?[\d\.,]+)"),
        "humitat_mitjana": _num(seg, r"Humitat relativa mitjana\s+([\d\.,]+)"),
        "precipitacio": _num(seg, r"Precipitació acumulada\s+([\d\.,]+)"),
        "gruix_neu": _num(seg, r"Gruix de neu màxim\s+([\d\.,]+)"),
        "ratxa_maxima": _num(seg, r"Ratxa màxima del vent \(6 m\)\s+([\d\.,]+)"),
    }
    # Últim tram de 30 min publicat (hora TU a la pàgina; +1 h a l'hivern).
    rows = re.findall(r"(\d{2}:\d{2})\s*-\s*(\d{2}:\d{2})\s+(-?[\d\.,]+)\s+(-?[\d\.,]+)\s+(-?[\d\.,]+)\s+([\d\.,]+)\s+([\d\.,]+)\s+([\d\.,]+)", seg)
    if rows:
        last = rows[-1]
        out["darrer_tram_tu"] = "%s - %s" % (last[0], last[1])
        out["darrer_tm"] = last[2]
        out["darrer_gn"] = last[7]
    return out


def meteocat_data(force=False):
    now = time.time()
    with _mlock:
        if not force and _meteocat["data"] is not None and now - _meteocat["ts"] < METEOCAT_TTL:
            return _meteocat["data"]
    try:
        page = _fetch(METEOCAT_URL, headers={"User-Agent": IMG_UA}, raw=True)
        data = _meteocat_parse(page)
        with _mlock:
            _meteocat.update(ts=time.time(), data=data, error=None)
        return data
    except Exception as e:  # noqa: BLE001
        with _mlock:
            _meteocat["error"] = "%s: %s" % (type(e).__name__, e)
            data = _meteocat["data"]
        if data is not None:
            return data
        return {
            "font": "Meteocat (XEMA) — estació Z1 «Bonaigua (2.262 m)»",
            "url": METEOCAT_URL,
            "obtingut": None,
            "error": "%s: %s" % (type(e).__name__, e),
        }


# ---------------------------------------------------------------- meteo (referència)

def weather():
    now = time.time()
    with _wlock:
        if _weather["data"] is not None and now - _weather["ts"] < WEATHER_TTL:
            return _weather["data"]
    try:
        raw = _fetch(WEATHER_URL)
        c = raw.get("current") or {}
        code = int(c.get("weather_code") or 0)
        icon, desc = WMO.get(code, ("🌡️", "Sense dades"))
        data = {
            "temp": c.get("temperature_2m"),
            "feels": c.get("apparent_temperature"),
            "wind": c.get("wind_speed_10m"),
            "gust": c.get("wind_gusts_10m"),
            "precip": c.get("precipitation"),
            "snow": c.get("snowfall"),
            "code": code,
            "icon": icon,
            "desc": desc,
            "hora": c.get("time"),
            "font": "Open-Meteo (referència; la font oficial és Meteocat)",
        }
        with _wlock:
            _weather.update(ts=time.time(), data=data)
        return data
    except Exception:
        with _wlock:
            return _weather["data"]


# ---------------------------------------------------------------- càmera en directe

def _fetch_image(url):
    req = urllib.request.Request(url, headers={"User-Agent": IMG_UA, "Accept": "image/*"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read(), r.headers.get_content_type(), r.headers.get("Last-Modified")


def _downscale(data):
    try:
        from PIL import Image as PILImage
        im = PILImage.open(io.BytesIO(data))
        im.load()
        if im.width > 1600:
            im.thumbnail((1600, 1600))
        if im.mode != "RGB":
            im = im.convert("RGB")
        out = io.BytesIO()
        im.save(out, "JPEG", quality=82)
        return out.getvalue(), "image/jpeg"
    except Exception:
        return data, None


def _camera_image(cam_id="2070"):
    if cam_id not in CAMERAS:
        cam_id = "2070"
    now = time.time()
    with _camlock:
        ent = _camcache.get(cam_id)
        if ent and now - ent["fetched_ts"] < CAM_TTL:
            return ent
    try:
        raw, ctype, lm = _fetch_image(CAMERAS[cam_id][1])
        data, dctype = _downscale(raw)
        actualitzada = None
        if lm:
            try:
                actualitzada = parsedate_to_datetime(lm).astimezone(TZ).isoformat(timespec="seconds")
            except Exception:
                actualitzada = None
        ent = {
            "data": data,
            "ctype": dctype or ctype or "image/jpeg",
            "actualitzada": actualitzada or datetime.fromtimestamp(now, TZ).isoformat(timespec="seconds"),
            "fetched_ts": now,
            "fetched_iso": datetime.fromtimestamp(now, TZ).isoformat(timespec="seconds"),
        }
        with _camlock:
            _camcache[cam_id] = ent
        return ent
    except Exception:
        with _camlock:
            return _camcache.get(cam_id)


def _camera_meta(cam_id="2070"):
    if cam_id not in CAMERAS:
        cam_id = "2070"
    ent = _camera_image(cam_id)
    return {
        "id": cam_id,
        "nom": CAMERAS[cam_id][0],
        "font": "Baqueira Beret — webcams oficials",
        "url": "/camara.jpg?c=" + cam_id,
        "actualitzada": ent["actualitzada"] if ent else None,
        "obtinguda": ent["fetched_iso"] if ent else None,
        "pagina_font": "https://www.baqueira.es/ca/webcams",
    }


# ---------------------------------------------------------------- horari
OBRES_FESTIUS = {  # festius a Catalunya (només pel càlcul de proper canvi)
    "2026-12-25", "2026-12-26", "2027-01-01", "2027-01-06",
    "2027-04-02", "2027-04-05", "2027-05-17", "2027-06-24",
    "2027-08-15", "2027-09-11", "2027-09-24", "2027-10-12",
    "2027-11-01", "2027-12-06", "2027-12-08", "2027-12-25",
}


def _fmt_canvi(dt):
    dia = dt.strftime("%d/%m")
    return "%s a les %02d.%02d h" % (dia, dt.hour, dt.minute)


def proper_canvi_obres(now=None):
    """Pròxim canvi de l'horari d'obres (tall <-> pas alternatiu), o None."""
    from datetime import timedelta
    now = now or datetime.now(TZ)
    if now < OBRES_NADAL_INICI:
        # Abans de Nadal: pròxim tall feiner després d'ara.
        d = now
        for _ in range(14):
            if d.weekday() < 5 and d.date().isoformat() not in OBRES_FESTIUS:
                for a, b in OBRES_TALLS:
                    for t in (a, b):
                        cand = datetime.combine(d.date(), t, tzinfo=TZ)
                        if cand > now:
                            return ("tall" if t in (OBRES_TALLS[0][0], OBRES_TALLS[1][0]) else "obert", cand)
            d = d + timedelta(days=1)
            d = d.replace(hour=0, minute=0, second=0, microsecond=0)
        return None
    if now < OBRES_FI:
        # Aturada de Nadal: les obres (i els talls feiners) tornen l'11/01/2027.
        cand = OBRES_FI.replace(hour=8, minute=30)
        return ("tall", cand)
    d = now
    for _ in range(14):
        es_feiner = d.weekday() < 5 and d.date().isoformat() not in OBRES_FESTIUS
        if es_feiner:
            for a, b in OBRES_TALLS:
                c_in = datetime.combine(d.date(), a, tzinfo=TZ)
                c_out = datetime.combine(d.date(), b, tzinfo=TZ)
                if now < c_in:
                    return ("tall", c_in)
                if c_in <= now < c_out:
                    return ("obert", c_out)
        d = d + timedelta(days=1)
        d = d.replace(hour=0, minute=0, second=0, microsecond=0)
    return None


def previsio_obres_txt(now=None):
    r = proper_canvi_obres(now)
    if not r:
        return "Sense canvi d'horari previst proper"
    kind, cand = r
    if kind == "tall":
        return "Pròxim tancament previst: %s · obres" % _fmt_canvi(cand)
    return "Pròxima obertura prevista: %s · obres" % _fmt_canvi(cand)



def horari(now=None):
    """Estat de l'horari de les obres (públic, segons acord del 28/11/2026)."""
    now = now or datetime.now(TZ)
    if OBRES_NADAL_INICI <= now < OBRES_FI:
        return {
            "fase": "aturada_nadal",
            "titol": "Festes de Nadal: sense restriccions horàries per obres",
            "detall": "Segons l'acord d'obres, del 20 de desembre al 10 de gener s'aturen els talls "
                      "programats (feiners de 8.30 a 14.30 h i de 15.30 a 17.30 h).",
            "represa": "Les obres es reprenen l'11 de gener de 2027.",
            "ara_tall": False,
        }
    if now.weekday() >= 5:
        return {
            "fase": "cap_de_setmana",
            "titol": "Cap de setmana: pas alternatiu",
            "detall": "Dissabtes, diumenges i festius es circula amb pas alternatiu regulat per semàfors.",
            "represa": "Feiners: talls de 8.30 a 14.30 h i de 15.30 a 17.30 h.",
            "ara_tall": False,
        }
    ara = now.time()
    dins = any(a <= ara < b for a, b in OBRES_TALLS)
    return {
        "fase": "feiner",
        "titol": "Feiner: talls per obres",
        "detall": "De dilluns a divendres, tall total de 8.30 a 14.30 h i de 15.30 a 17.30 h. "
                  "Resta del dia, pas alternatiu.",
        "represa": "Dissabtes, diumenges i festius: pas alternatiu amb semàfors.",
        "ara_tall": dins,
    }


def build_payload(force=False):
    st = current(force=force)
    d = dict(st.get("data") or {})
    d["ruta"] = "Port de la Bonaigua (C-28)"
    d["meteo"] = weather()
    d["meteocat"] = meteocat_data()
    d["govern"] = gov_notes()
    d["horari"] = horari()
    d["camara"] = _camera_meta()
    d["stale"] = bool(st.get("error")) or bool(d.get("stale"))
    d["error"] = st.get("error")
    return d


# ---------------------------------------------------------------- HTML

def _fmt_data(iso):
    try:
        dt = datetime.fromisoformat(iso)
        return "%d de %s de %d a les %02d.%02d h" % (dt.day, MESOS[dt.month - 1], dt.year, dt.hour, dt.minute)
    except Exception:
        return iso or "—"


def _fmt_pubdate(pub):
    try:
        dt = parsedate_to_datetime(pub)
        if dt is not None and dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(TZ)
        return "%d de %s de %d a les %02d.%02d h" % (dt.day, MESOS[dt.month - 1], dt.year, dt.hour, dt.minute)
    except Exception:
        return pub or "—"


def _fmt_sct_data(s):
    if not s:
        return "—"
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})\s+(\d{1,2}):(\d{2})", str(s))
    if not m:
        return str(s)
    d_, mo, y, hh, mm = m.groups()
    y = int(y)
    if y < 100:
        y += 2000
    return "%d de %s de %d, %02d.%02d h" % (int(d_), MESOS[int(mo) - 1], y, int(hh), int(mm))


def _esc(v):
    return html.escape(str(v if v is not None else ""))


def html_page(force=False):
    d = build_payload(force=force)
    status = d.get("status", "desconegut")
    meta = {
        "obert": ("OBERT", "Es pot circular · sense incidència a la C-28", "ok"),
        "restringit": ("AMB RESTRICCIONS", "Circulació amb restriccions a la C-28", "warn"),
        "cut": ("TALLAT", "No es pot circular per la Bonaigua", "bad"),
        "desconegut": ("SENSE DADES", "No s'ha pogut comprovar ara", "unk"),
    }.get(status, ("SENSE DADES", "No s'ha pogut comprovar ara", "unk"))
    word, sub, cls = meta

    incs = d.get("incidencies") or []
    h = d.get("horari") or {}

    # L'avís SCT «Calçada tallada» (tipus obra, origen Previsions) és una previsió
    # de tot el període d'obres creada el 02/11, sense data de fi: no vol dir tall
    # continu. La pregunta útil és si ara, amb l'horari d'obres, es pot passar.
    # Però qualsevol altra incidència (neu, accident...) mana sobre aquesta
    # previsió: si el SCT publica un tall per neu darrere l'avís d'obres, la
    # pàgina l'ha de mostrar, no amagar-lo sota el «OBERT» de la previsió.
    def _es_obra_programada(inc):
        if not inc:
            return False
        causa_low = str(inc.get("causa") or inc.get("estat") or "").lower()
        if any(w in causa_low for w in ("neu", "nevada", "gel", "pluja", "boira", "vent", "allau", "meteorol", "accident", "col·lisió", "colisio", "vehicle", "incendi")):
            return False
        return (
            inc.get("tipus_codi") == 3
            or "Previsions" in str(inc.get("origen") or "")
            or "talús" in causa_low or "talus" in causa_low
        )

    planned_inc = next((x for x in incs if _es_obra_programada(x)), None)
    altres = [x for x in incs if not _es_obra_programada(x)]
    other_inc = next(
        (x for x in altres if "tallada" in str(x.get("estat") or "").lower()),
        altres[0] if altres else None,
    )
    inc0 = other_inc or planned_inc or (incs[0] if incs else {})

    now_dt = datetime.now(TZ)

    def _sct_dt(v):
        if not v:
            return None
        m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})\s+(\d{1,2}):(\d{2})", str(v))
        if not m:
            return None
        dd, mo, yy, hh, mm = m.groups()
        yy = int(yy) + (2000 if int(yy) < 100 else 0)
        try:
            return datetime(yy, int(mo), int(dd), int(hh), int(mm), tzinfo=TZ)
        except Exception:
            return None

    # Una incidència amb inici en el futur encara no talla: és una previsió.
    future_altres = [x for x in altres if _sct_dt(x.get("desde")) is not None and _sct_dt(x.get("desde")) > now_dt]
    if future_altres and other_inc is not None and id(other_inc) in {id(x) for x in future_altres}:
        actives = [x for x in altres if id(x) not in {id(y) for y in future_altres}]
        other_inc = next(
            (x for x in actives if "tallada" in str(x.get("estat") or "").lower()),
            actives[0] if actives else None,
        )
        inc0 = other_inc or planned_inc or (incs[0] if incs else {})

    previsio_txt = previsio_obres_txt()
    if future_altres:
        fx = min(future_altres, key=lambda x: _sct_dt(x.get("desde")))
        previsio_txt = "Tancament previst: %s · %s" % (
            _fmt_sct_data(fx.get("desde")), fx.get("causa") or fx.get("estat") or "incidència")
    details_html = ""
    note = ""
    detail_rows = None  # sense dades/error: cap cartelló de detalls (evita UnboundLocalError)
    if status == "desconegut" or d.get("error"):
        pass  # word/sub els ja marca SENSE DADES
    elif other_inc is not None and status in ("cut", "restringit"):
        # Incidència real (neu, accident...): preval sobre la previsió d'obres.
        motiu = other_inc.get("causa") or other_inc.get("estat") or "—"
        causa_low = str(motiu).lower()
        motiu_txt = motiu
        if any(w in causa_low for w in ("neu", "nevada", "gel", "pluja", "boira", "vent", "allau", "meteorol")):
            motiu_txt = motiu + " · meteo"
        if "tallada" in str(other_inc.get("estat") or "").lower():
            word, sub, cls = (
                "TALLAT", "No es pot circular per la Bonaigua ara", "bad")
        else:
            word, sub, cls = (
                "AMB RESTRICCIONS", "Circulació amb restriccions a la Bonaigua ara", "warn")
        fi_raw = other_inc.get("fi")
        fi_dt = _sct_dt(fi_raw)
        if fi_dt is not None and fi_dt > now_dt:
            prev_txt = "Pròxima obertura prevista: %s (segons SCT)" % _fmt_sct_data(fi_raw)
        elif fi_raw:
            prev_txt = "Fi previst: %s (segons SCT)" % _fmt_sct_data(fi_raw)
        else:
            prev_txt = "El SCT no publica cap hora de reobertura"
        detail_rows = [
            ("Des de", _fmt_sct_data(other_inc.get("desde"))),
            ("Motiu", motiu_txt),
            ("Pròxima previsió", prev_txt),
        ]
        inc0 = other_inc
    elif planned_inc is not None and h.get("fase") == "aturada_nadal":
        word, sub, cls = (
            "OBERT", "Sí: es pot passar per la Bonaigua", "ok")
        creat_curta = str(planned_inc.get("desde") or "")[:5]
        avis_txt = ("Avís programat del %s · encara publicat" % creat_curta) if len(creat_curta) == 5 else "Avís programat · encara publicat"
        detail_rows = [
            ("Ara", "Sense tall actiu"),
            ("Pròxima previsió", previsio_txt),
            ("Avís SCT", avis_txt),
        ]
        note = '<aside class="note">ℹ Hi ha un avís programat del SCT encara publicat; ara no hi ha cap tall actiu segons l\'horari publicat. Consulta el mapa del SCT per al detall.</aside>'
        inc0 = planned_inc
    elif planned_inc is not None and h.get("ara_tall"):
        word, sub, cls = (
            "TALLAT", "Ara no: tall d'obres en curs a la Bonaigua", "bad")
        detail_rows = [
            ("Ara", "Tall total en curs"),
            ("Pròxima previsió", previsio_txt),
            ("Avís SCT", "«%s» (%s), des del %s" % (planned_inc.get("estat") or "incidència", planned_inc.get("causa") or "programada", _fmt_sct_data(planned_inc.get("desde")))),
        ]
        inc0 = planned_inc
    elif planned_inc is not None and status in ("cut", "restringit"):
        word, sub, cls = (
            "PAS ALTERNATIU", "Es pot passar amb pas alternatiu regulat", "warn")
        detail_rows = [
            ("Ara", "Pas alternatiu amb semàfors"),
            ("Pròxima previsió", previsio_txt),
            ("Avís SCT", "«%s» (%s), des del %s" % (planned_inc.get("estat") or "incidència", planned_inc.get("causa") or "programada", _fmt_sct_data(planned_inc.get("desde")))),
        ]
        inc0 = planned_inc
    elif future_altres and other_inc is None and planned_inc is None:
        word, sub, cls = (
            "OBERT", "Es pot circular ara · cap tall actiu", "ok")
        detail_rows = [
            ("Ara", "Obert · sense tall actiu"),
            ("Pròxima previsió", previsio_txt),
        ]
    elif status in ("cut", "restringit") and incs:
        motiu = inc0.get("causa") or inc0.get("estat") or "—"
        causa_low = str(motiu).lower()
        motiu_txt = motiu
        if any(w in causa_low for w in ("neu", "nevada", "gel", "pluja", "boira", "vent", "allau", "meteorol")):
            motiu_txt = motiu + " · meteo"
        fi_raw = inc0.get("fi")
        fi_dt = _sct_dt(fi_raw)
        if fi_dt is not None and fi_dt > now_dt:
            prev_txt = "Pròxima obertura prevista: %s (segons SCT)" % _fmt_sct_data(fi_raw)
        elif fi_raw:
            prev_txt = "Fi previst: %s (segons SCT)" % _fmt_sct_data(fi_raw)
        elif future_altres:
            prev_txt = previsio_txt
        else:
            prev_txt = "El SCT no publica cap hora de reobertura"
        detail_rows = [
            ("Des de", _fmt_sct_data(inc0.get("desde"))),
            ("Motiu", motiu_txt),
            ("Pròxima previsió", prev_txt),
        ]
    elif status == "obert":
        detail_rows = [
            ("Ara", "Obert · sense incidències"),
            ("Pròxima previsió", previsio_txt),
        ]
    else:
        detail_rows = None

    if detail_rows:
        if inc0.get("km") and "Bonaigua" in sub and "km" not in sub:
            sub += " · C-28 km " + str(inc0["km"]).replace(".", ",")
        details_html = '<dl class="details">' + "".join(
            '<div><dt>%s</dt><dd>%s</dd></div>' % (_esc(k), _esc(v)) for k, v in detail_rows) + "</dl>"

    def num(v):
        s = str(v)
        if s.endswith(".0"):
            s = s[:-2]
        return s.replace(".", ",")

    m = d.get("meteocat") or {}
    tiles = []
    if m.get("temp_mitjana") is not None:
        tiles.append(("🌡️", "Temperatura", "%s °C" % num(m["temp_mitjana"])))
    if m.get("gruix_neu") is not None:
        tiles.append(("❄️", "Neu", "%s cm" % num(m["gruix_neu"])))
    if m.get("ratxa_maxima") is not None:
        tiles.append(("💨", "Vent", "%s km/h" % num(m["ratxa_maxima"])))
    if m.get("precipitacio"):
        tiles.append(("🌧️", "Pluja", "%s mm" % num(m["precipitacio"])))
    meteo_html = "".join(
        '<div class="tile"><span class="ticon" aria-hidden="true">%s</span><span class="tlabel">%s</span><span class="tval">%s</span></div>'
        % (_esc(icon), _esc(label), _esc(val)) for icon, label, val in tiles)

    cam = d.get("camara") or {}
    cam_raw = cam.get("actualitzada") or ""
    cam_hm = cam_raw[11:16] if len(cam_raw) >= 16 and cam_raw[10] == "T" else (_fmt_data(cam_raw) if cam_raw else "—")
    upd_raw = d.get("actualitzat") or ""
    upd_hm = upd_raw[11:16] if len(upd_raw) >= 16 and upd_raw[10] == "T" else (_fmt_data(upd_raw) if upd_raw else "—")
    sct_raw = d.get("data_peticio_sct") or ""
    sct_hm = sct_raw[9:14] if len(sct_raw) >= 14 else sct_raw
    stale = '<span class="warn">dades en memòria</span>' if d.get("error") else ""

    if d.get("error"):
        source_txt = "⚠ Sense connexió amb el SCT ara: es mostren les últimes dades rebudes."
    else:
        avis_part = ""
        if inc0.get("identificador"):
            avis_part = " · avís núm. %s" % inc0["identificador"]
            if inc0.get("versio"):
                avis_part += " v%s" % inc0["versio"]
        source_txt = "✓ Font: Servei Català de Trànsit (SCT)%s · consultat a les %s" % (avis_part, upd_hm)

    info_html = """
<div class="modal-overlay" id="info-panel" hidden>
<section class="info-panel" role="dialog" aria-modal="true" aria-labelledby="info-titol">
<div class="info-head"><h2 id="info-titol">ℹ Informació i fonts</h2><button type="button" class="close-info" id="info-close" aria-label="Tanca la informació">✕ Tanca</button></div>
<p class="disc"><strong>Avís:</strong> pàgina informativa, <strong>no oficial</strong>. No substitueix el SCT, Territori ni el 012, i no garanteix el pas lliure en sortir. En cas de dubte: mapa del SCT o 012.</p>
<h3>Com llegir el cartelló</h3>
<ul>
<li><strong>OBERT (verd):</strong> ara es pot passar, sense cap tall ni restricció activa publicada. <strong>TALLAT (vermell)</strong> / <strong>AMB RESTRICCIONS (ambre):</strong> hi ha un tall o una restricció activa publicada pel SCT, sigui quin sigui el motiu (obres, meteorologia, accident…). Una incidència activa mana sobre qualsevol avís programat.</li>
<li><strong>PAS ALTERNATIU (ambre):</strong> es pot passar, amb pas alternatiu o circulació regulada, fora d'un horari de tall programat.</li>
<li><strong>Pròxima previsió:</strong> el següent tancament o obertura previst, sigui quin sigui el motiu. Pot venir d'una incidència futura o activa del SCT, o d'un horari programat; si no hi ha cap hora publicada, s'indica expressament.</li>
<li>Un avís programat del SCT pot estar publicat per a tot un període sense que el tall sigui continu: el cartelló distingeix entre tall actiu ara i previsió, i una incidència activa sempre té prioritat.</li>
</ul>
<h3>Fonts</h3>
<ul>
<li><strong>Estat:</strong> Servei Català de Trànsit (SCT), consultat cada 2 minuts — <a href="https://cit.transit.gencat.cat/cit/AppJava/views/incidents.xhtml" target="_blank" rel="noopener">mapa ↗</a>. El número d'avís i l'hora surten al cartelló.</li>
<li><strong>Horaris programats:</strong> quan el SCT o l'administració publiquen horaris de talls o restriccions, la pàgina els aplica com a previsió; sempre preval una incidència activa.</li>
<li><strong>Meteo:</strong> Meteocat (XEMA Z1, Bonaigua 2.262 m) — <a href="https://www.meteo.cat/observacions/xema/dades?codi=Z1" target="_blank" rel="noopener">observacions ↗</a>. Mesura a l'estació, no previsió del tram.</li>
</ul>
<p>Abans de sortir, comprova el mapa o truca al <a href="tel:012">012</a>. Amb neu, gel o mala visibilitat, extrema les precaucions encara que el cartelló estigui en verd.</p>
</section>
</div>
"""

    head = """<!doctype html>
<html lang="ca"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Port de la Bonaigua</title>
<style>
 :root{--bg:#f5f1e8;--card:#ffffff;--ink:#111827;--muted:#334155;--line:#ddd3bd;--blue:#064e96}
 *{box-sizing:border-box}
 html,body{height:100%}
 body{margin:0;background:var(--bg);color:var(--ink);font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;font-size:18px;line-height:1.45;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
 .wrap{min-height:100dvh;max-width:880px;margin:0 auto;padding:14px 16px 16px;display:flex;flex-direction:column;justify-content:center;gap:12px}
 header.top{display:flex;justify-content:space-between;align-items:center;gap:12px}
 header.top h1{font-size:1.45rem;line-height:1.15;margin:0;font-weight:800;letter-spacing:-.01em;white-space:nowrap}
 .clock{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:7px 12px;font-size:1.05rem;font-weight:800;font-variant-numeric:tabular-nums;white-space:nowrap}
 .head-actions{display:flex;align-items:center;gap:8px}
 button.refresh{display:inline-flex;align-items:center;justify-content:center;width:38px;height:38px;padding:0;background:var(--card);border:1px solid var(--line);border-radius:999px;font:inherit;font-weight:800;line-height:1;cursor:pointer;color:var(--ink)}button.refresh svg{width:20px;height:20px;display:block}button.refresh.spin svg{animation:rot .65s linear}@keyframes rot{to{transform:rotate(360deg)}}.refresh-count{font-size:.85rem;font-weight:700;color:var(--muted);font-variant-numeric:tabular-nums;white-space:nowrap}
 .details{display:grid;grid-template-columns:1fr 1fr;gap:8px;max-width:40em;margin:14px auto 0;text-align:left}
 .details div{background:rgba(0,0,0,.26);border:1px solid rgba(255,255,255,.28);border-radius:12px;padding:9px 12px;min-width:0}
 .details div:last-child{grid-column:1/-1}
 .details dt{font-size:.78rem;font-weight:800;letter-spacing:.06em;text-transform:uppercase;opacity:.92}
 .details dd{margin:2px 0 0;font-size:1.04rem;font-weight:650;line-height:1.35}
 .status{border-radius:22px;padding:22px 20px 20px;color:#fff;text-align:center;box-shadow:0 10px 28px rgba(17,24,39,.18)}
 .status.bad{background:linear-gradient(135deg,#b42318,#8a1710)}
 .status.ok{background:linear-gradient(135deg,#187a3a,#0f5a2a)}
 .status.warn{background:linear-gradient(135deg,#b26a00,#834d00)}
 .status.unk{background:linear-gradient(135deg,#4b5565,#2f3742)}
 .word{font-size:clamp(3.4rem,14vw,7rem);font-weight:900;line-height:.95;letter-spacing:-.015em;text-wrap:balance}
 .word-warn{font-size:clamp(2rem,9vw,4.6rem);line-height:1.02}
 .word-unk{font-size:clamp(2.2rem,10vw,5rem)}
 .sub{font-size:clamp(1.15rem,2.8vw,1.45rem);font-weight:650;margin:10px auto 0;max-width:32em;text-wrap:balance}
 .source{font-size:.98rem;font-weight:700;opacity:1;margin:12px auto 0;text-wrap:balance}
 .note{background:#fff3d6;border:1px solid #b96a00;color:#5b2e00;border-radius:14px;padding:12px 16px;font-size:1.06rem;font-weight:600;line-height:1.45;text-wrap:balance;text-align:center}
 .tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(0,1fr));gap:10px}
 .tile{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:10px 14px;min-width:0;overflow:hidden;text-align:center}
 .ticon{display:block;font-size:1.6rem;line-height:1;margin-bottom:5px}
 .tlabel{display:block;font-size:.92rem;font-weight:800;letter-spacing:.05em;text-transform:uppercase;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
 .tval{display:block;font-size:clamp(1.15rem,4.6vw,1.6rem);font-weight:850;line-height:1.15;margin-top:2px;font-variant-numeric:tabular-nums;white-space:nowrap}
 footer{display:grid;grid-template-columns:1fr auto 1fr;align-items:center;column-gap:16px;row-gap:10px;color:var(--muted);font-size:1.06rem;font-weight:650}
 footer .foot-info{justify-self:end;grid-column:3}
 footer .foot-main{display:inline-flex;gap:10px 16px;align-items:center;justify-content:center;justify-self:center;grid-column:2}
 footer .disclaimer{grid-column:1/-1;text-align:center;font-size:.72rem;font-weight:600;color:var(--muted);margin:0;line-height:1.35}
 footer .disclaimer a{color:inherit;background:transparent;border:0;border-radius:0;padding:0;font-weight:inherit;text-decoration:underline;text-underline-offset:2px}
 footer .disclaimer a:active{text-decoration:underline}
 footer a,footer button{color:var(--blue);font-weight:800;text-decoration:none;background:var(--card);border:1px solid var(--line);border-radius:999px;padding:8px 14px;font:inherit;font-size:1rem;cursor:pointer}
 footer a:active{text-decoration:underline}
 footer .warn{color:#8d1a13;font-weight:700}
.modal-overlay{position:fixed;inset:0;background:rgba(17,24,39,.58);display:flex;align-items:center;justify-content:center;padding:16px;z-index:50}
.modal-overlay[hidden]{display:none!important}
.info-panel{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:18px 18px 14px;font-size:.98rem;color:var(--ink);width:min(640px,100%);max-height:calc(100dvh - 32px);overflow:auto;box-shadow:0 18px 50px rgba(17,24,39,.35)}
.info-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px}
.info-head h2{margin:2px 0 0}
button.close-info{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:6px 12px;font:inherit;font-weight:800;cursor:pointer;color:var(--ink);white-space:nowrap}
.info-panel h2{font-size:1.1rem;margin:0 0 8px}
.info-panel h3{font-size:.92rem;margin:14px 0 6px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted)}
.info-panel p,.info-panel li{margin:6px 0;line-height:1.45}
.info-panel ul{margin:6px 0;padding-left:1.2em}
.info-panel a{color:var(--blue);font-weight:700;word-break:break-word}
.info-panel .disc{background:#fff3d6;border:1px solid #b96a00;border-radius:12px;padding:10px 12px}
 @media (max-width:420px){.wrap{padding:10px 12px 12px;gap:10px}header.top{gap:8px}header.top h1{font-size:1rem}.clock{padding:5px 8px;font-size:.9rem}.head-actions{gap:6px}.refresh-count{font-size:.78rem}button.refresh{width:34px;height:34px;padding:0}.status{padding:16px 12px 13px}.word{font-size:3.1rem}.word-warn{font-size:1.7rem}.word-unk{font-size:1.9rem}.sub{font-size:1.02rem;margin-top:7px}.source{font-size:.82rem;margin-top:9px}.note{padding:9px 12px;font-size:.92rem}.details{margin-top:10px;gap:6px}.details div{padding:7px 9px;border-radius:10px}.details dt{font-size:.68rem}.details dd{font-size:.88rem;line-height:1.28}.tiles{gap:8px}.tile{padding:8px 6px}.ticon{font-size:1.15rem;margin-bottom:3px}.tlabel{font-size:.68rem;letter-spacing:.01em}.tval{font-size:.98rem;margin-top:1px}footer a,footer button{padding:6px 9px;font-size:.84rem;white-space:nowrap}footer .foot-main{gap:6px}}
 @media (max-height:640px){.word{font-size:3rem}.word-warn{font-size:2rem}.status{padding:16px 14px}}
 @media (max-width:420px){.modal-overlay{padding:8px}.info-panel{padding:12px 14px 10px;max-height:calc(100dvh - 16px);font-size:.86rem}.info-panel h3{margin:10px 0 4px}.info-panel p,.info-panel li{margin:4px 0;line-height:1.38}}
</style></head><body>
"""
    body = (
        '<main class="wrap">'
                '<header class="top"><h1>Port de la Bonaigua</h1><div class="head-actions"><time class="clock">' 
        + _esc(upd_hm) + '</time><button type="button" class="refresh" onclick="location.href=\'/?f=1\'" aria-label="Torna a consultar el SCT ara" title="Torna a consultar el SCT ara"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg></button><span class="refresh-count" id="refresh-count" title="Actualització automàtica cada 2 minuts"></span></div></header>'
        '<section class="status ' + cls + '"><div class="word word-' + cls + '">' + _esc(word) + '</div>'
        '<p class="sub">' + _esc(sub) + '</p>' + details_html + '<p class="source">' + _esc(source_txt) + '</p></section>' + note
        + (('<div class="tiles">' + meteo_html + '</div>') if meteo_html else '')
        + '<footer><span class="foot-main">'
        '<a href="https://cit.transit.gencat.cat/cit/AppJava/views/incidents.xhtml" target="_blank" rel="noopener">Mapa SCT ↗</a>'
        + stale
        + '<a href="tel:012">📞 012</a></span>'
        + '<button type="button" class="foot-info" id="info-btn" aria-haspopup="dialog" aria-expanded="false" aria-controls="info-panel" onclick="openInfo()">ℹ Info</button>'
        + '<p class="disclaimer">Pàgina informativa, no oficial. Fet per <a href="https://github.com/hrodres/port-de-la-bonaigua" target="_blank" rel="noopener">hrodres</a></p>'
        + '</footer>' + info_html + '</main>'
        '<script>'
        'function openInfo(){var p=document.getElementById(\'info-panel\');if(!p)return;p.hidden=false;document.getElementById(\'info-btn\').setAttribute(\'aria-expanded\',\'true\');var c=document.getElementById(\'info-close\');if(c)c.focus();}'
        'function closeInfo(){var p=document.getElementById(\'info-panel\');if(!p||p.hidden)return;p.hidden=true;document.getElementById(\'info-btn\').setAttribute(\'aria-expanded\',\'false\');document.getElementById(\'info-btn\').focus();}'
        'document.getElementById(\'info-close\').addEventListener(\'click\',closeInfo);'
        'document.getElementById(\'info-panel\').addEventListener(\'click\',function(e){if(e.target===this)closeInfo();});'
        'document.addEventListener(\'keydown\',function(e){if(e.key===\'Escape\')closeInfo();});'
        'if(location.hash===\'#info\')openInfo();'
        '(function(){var el=document.getElementById(\'refresh-count\');var btn=document.querySelector(\'button.refresh\');var left=120;function show(){if(el){var m=Math.floor(left/60);var ss=left%60;el.textContent=\'en \'+m+\':\'+(ss<10?\'0\':\'\')+ss;}}show();if(btn)btn.addEventListener(\'click\',function(){btn.classList.add(\'spin\');});var iv=setInterval(function(){var p=document.getElementById(\'info-panel\');if(p&&!p.hidden)return;left-=1;if(left<=0){clearInterval(iv);if(btn)btn.classList.add(\'spin\');setTimeout(function(){location.href=\"/?f=1\";},650);return;}show();},1000);})();'
        '</script></body></html>'
    )
    return head + body

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype, cache="no-store", head=False):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if not (head or getattr(self, "command", "") == "HEAD"):
            self.wfile.write(b)

    def do_HEAD(self):
        self._handle(head=True)

    def do_GET(self):
        self._handle(head=False)

    def _handle(self, head=False):
        _split = urllib.parse.urlsplit(self.path)
        path = _split.path or "/"
        _qs = urllib.parse.parse_qs(_split.query)
        force = any(k in _qs for k in ("f", "force", "refresh"))
        if path != "/":
            path = path.rstrip("/") or "/"
        if path in ("/", "/index.html"):
            self._send(200, html_page(force=force), "text/html; charset=utf-8")
        elif path == "/status.json":
            self._send(200, json.dumps(build_payload(force=force), ensure_ascii=False), "application/json; charset=utf-8")
        elif path == "/camara.jpg":
            cam_id = urllib.parse.parse_qs(
                urllib.parse.urlsplit(self.path).query).get("c", ["2070"])[0]
            ent = _camera_image(cam_id)
            if ent:
                self._send(200, ent["data"], ent["ctype"], cache="private, max-age=120")
            else:
                self._send(502, json.dumps({"error": "camera_unavailable"}), "application/json")
        elif path == "/healthz":
            st = current()
            d = st.get("data") or {}
            self._send(200, json.dumps({
                "ok": not bool(st.get("error")), "stale": bool(d.get("stale")),
                "age_s": round(time.time() - st.get("ts", 0), 1),
                "error": st.get("error")}), "application/json; charset=utf-8")
        elif path.startswith("/assets/"):
            name = os.path.basename(path)
            fp = os.path.join(ASSETS, name)
            if name.lower().endswith((".jpg", ".jpeg")) and os.path.isfile(fp):
                with open(fp, "rb") as f:
                    self._send(200, f.read(), "image/jpeg", cache="public, max-age=86400")
            else:
                self._send(404, json.dumps({"error": "not_found"}), "application/json")
        else:
            self._send(404, json.dumps({"error": "not_found"}), "application/json")


def main():
    srv = ThreadingHTTPServer((BIND, PORT), Handler)
    print("bonaigua-web en http://%s:%d  (TZ %s)" % (BIND, PORT, TZ), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
